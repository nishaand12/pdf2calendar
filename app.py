# app.py
from flask import Flask, render_template, request, redirect, url_for, session
import pandas as pd
from helpers import extract_text_from_pdf, apology, add_dates, create_calendar, match_line_items, add_material_reminders, add_subcontractor_reminders
import logging
from logging.handlers import RotatingFileHandler
from flask_cors import CORS
import json
from dotenv import load_dotenv
import os
from google_auth_oauthlib.flow import Flow
from google.oauth2.credentials import Credentials
import google.auth.transport.requests
from werkzeug.middleware.proxy_fix import ProxyFix
from zoneinfo import ZoneInfo

load_dotenv()

CLIENT_ID = os.getenv('CLIENT_ID')
CLIENT_SECRET = os.getenv('CLIENT_SECRET')
SECRET_KEY = os.getenv('SECRET_KEY')


app = Flask(__name__)
app.secret_key = SECRET_KEY
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
CORS(app) #enables CORS for all routes

# Configure the root logger to write to a file
handler = RotatingFileHandler('app.log', maxBytes=10000, backupCount=1)
handler.setLevel(logging.DEBUG)
logging.getLogger().addHandler(handler)

@app.before_request
def log_request_info():
    app.logger.debug(f"Request Method: {request.method}")
    app.logger.debug(f"Request Path: {request.path}")

@app.after_request
def after_request(response):
    """Ensure responses aren't cached"""
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Expires"] = 0
    response.headers["Pragma"] = "no-cache"
    return response

# set region names for adding new row at the top
REGION_NAMES = {
    1: 'Victoria',
    2: 'Oak Bay',
    3: 'Saanich',
    4: 'Esquimalt'
}


@app.route('/', methods=['GET'])
def upload_file():
    return render_template('index.html')

@app.route('/upload', methods=['POST'])
def handle_upload():
    if 'file' not in request.files:
        return apology("No File uploaded", 400)
    file = request.files['file']
    if file.filename =='':
        return apology('No selected file', 400)
    if not file.filename.lower().endswith('.pdf'):
        return apology('Invalid file type. Only PDF files are allowed.', 400)
    
    # Get the input start date from the html page
    start_date_str = request.form.get('startDate')
    if not start_date_str:
        return apology('Start date not provided', 400)
    start_date = pd.to_datetime(start_date_str).replace(hour=9, minute=0, second=0)
    # save the start date to the session
    session['start_date'] = start_date.isoformat()

    # Get the user input municipality from the html page
    region = int(request.form.get('region'))
    if not region:
        return apology('Municipality not provided', 400)
    session['region'] = region
    region_name = REGION_NAMES.get(region, 'Unknown')

    try:
        # Parse the uploaded PDF
        df, project_name, project_address = extract_text_from_pdf(file)
    except ValueError as ve:
        return apology(f"Error extracting text from pdf: {ve}", 400)
    except Exception as e:
        return apology(f"An unexpected error occurred extracting text from pdf: {e}", 400)
    try:
        # add a new row at the top for permit buffer
        new_row = {col: "" for col in df.columns}
        new_row['Name'] = f"{region_name} permits"
        new_row['Description'] = f"Buffer event for {region_name} permits"
        df = pd.concat([pd.DataFrame([new_row]), df], ignore_index=True)
    except Exception as e:
        return apology(f"Error adding Permit buffer row: {e}", 400)
    # save the dataframe to the session
    session['df'] = df.to_json(orient='split')
    session['project_name'] = project_name
    session['project_address'] = project_address

    try:    
        df_columns = df.columns.tolist()
        df_data = df.to_dict(orient='records')
    except Exception as e:
        return apology(f"Error converting dataframe to lists: {e}", 400)
    #prepare columns for tabulator
    try:
        table_columns = [{"title": col, "field": col, "editor": "input"} for col in df_columns]
    except Exception as e:
        return apology(f"Error preparing table columns: {e}", 400)
    # Display the DataFrame in my template
    return render_template('dataframe.html', df_columns=df_columns, df_data=df_data, table_columns=table_columns)

@app.route('/save_dataframe', methods=['POST'])
def save_dataframe():
    logger=app.logger
    try:
        table_data_json = request.form.get('table_data')
        if not table_data_json:
            return apology('No table data', 400)
        
        table_data = json.loads(table_data_json)
        if table_data:
            df = pd.DataFrame(table_data, columns=["Name", "Description"])
            
            # get the json string of the start date from the session
            start_date_str = session.get('start_date')
            if not start_date_str:
                return apology('Start date not found in session', 400)
            start_date = pd.to_datetime(start_date_str)
            
            # try adding dates to the dataframe
            try:
                dfv1 = add_dates(df, start_date)
            except Exception as e:
                logger.error(f"Error adding dates: {e}")
                return apology(f"Error adding dates: {e}", 400)

            # try matching the items in the dataframe with the item library to modify dates
            try:
                dfv1 = match_line_items(dfv1, 'item_library.json')
                logger.debug(f"dfv1 after match line items: {dfv1}")
            except ValueError as ve:
                return apology(f"Error matching items: {ve}", 400)
            except Exception as e:
                return apology(f"Unexpected error matching items: {e}", 400)
            
            # try matching the items in the dataframe with the item library to add material reminder events
            try:
                dfv1 = add_material_reminders(dfv1, 'item_library.json')
                logger.debug(f"dfv1 after add material reminders: {dfv1}")
            except ValueError as ve:
                return apology(f"Error matching items: {ve}", 400)
            except Exception as e:
                return apology(f"Unexpected error matching items: {e}", 400)

            # try matching the items in the dataframe with the item library to add subcontractor reminder events
            try:
                dfv1 = add_subcontractor_reminders(dfv1, 'item_library.json')
                logger.debug(f"dfv1 after add material reminders: {dfv1}")
            except ValueError as ve:
                return apology(f"Error matching items: {ve}", 400)
            except Exception as e:
                return apology(f"Unexpected error matching items: {e}", 400)
           
            # Convert datetime columns to ISO format strings without timezone info
            dfv1['Start_date'] = dfv1['Start_date'].apply(
                lambda x: x.strftime('%Y-%m-%dT%H:%M:%S') if pd.notnull(x) else ''
            )
            dfv1['End_date'] = dfv1['End_date'].apply(
                lambda x: x.strftime('%Y-%m-%dT%H:%M:%S') if pd.notnull(x) else ''
            )

            # save the updated dataframe back to the session
            session['df'] = dfv1.to_json(orient='split', date_format='iso')

            # prep table for tabulator
            table_columns = []
            try:
                for col in dfv1.columns:
                    if col in ['Start_date', 'End_date']:
                        table_columns.append({
                            "title": col,
                            "field": col,
                            "editor": "flatpickrEditor",
                        })
                    else:
                        table_columns.append({"title": col, "field": col, "editor": "input"})
            except Exception as e:
                return apology(f"Error preparing table columns: {e}", 400)
            table_data = dfv1.to_dict(orient='records')
            return render_template('dataframev1.html', table_columns=table_columns, table_data=table_data)
        else:
            return apology('No table data', 400)
    except Exception as e:
        return apology(f"Error saving dataframe: {e}", 400)
    
@app.route('/submit', methods=['POST'])
def submit():
    try:
        table_json_data = request.form.get('table_data')
        if not table_json_data:
            return apology('No json data', 400)
        
        table_data = json.loads(table_json_data)
        if not table_data:
            return apology('No table data', 400)
        
        df = pd.DataFrame(table_data, columns=["Name", "Description", "Start_date", "End_date", "Attendees"])

         # Log the received date values
        app.logger.debug(f"Received Start_date values: {df['Start_date'].tolist()}")
        app.logger.debug(f"Received End_date values: {df['End_date'].tolist()}")

        if table_data:
            # Parse dates using the same format
            df['Start_date'] = pd.to_datetime(df['Start_date'], format='ISO8601')
            df['End_date'] = pd.to_datetime(df['End_date'], format='ISO8601')

             # Log the received date strings
            # print("Received Start_date values:")
            # print(df['Start_date'].tolist())
            # print("Received End_date values:")
            # print(df['End_date'].tolist())
            
            # store the final dataframe in the session
            session['df'] = df.to_json(orient='split', date_format='iso')
            return redirect(url_for('authorize'))
        else:
            return apology('No table data', 400)
    except Exception as e:
        return apology(f"Error saving dataframe: {e}", 400)

@app.route('/authorize')
def authorize():
    flow = Flow.from_client_config(
        {
            "web": {
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": [url_for('oauth2callback', _external=True)],
            }
        },
        scopes=['https://www.googleapis.com/auth/calendar'],
        redirect_uri=url_for('oauth2callback', _external=True)
    )

    authorization_url, state = flow.authorization_url(
        access_type='offline',
        include_granted_scopes='true',
        prompt='consent'
    )
    session['state'] = state
    # remove this PRINT STATEMENT BEFORE FINAL DEPLOYMENT - for debugging
    print("redirect URI:", url_for('oauth2callback', _external=True))
    return redirect(authorization_url)

@app.route('/oauth2callback')
def oauth2callback():
    app.logger.info("Received callback")
    app.logger.info(f"Request URL: {request.url}")
    if 'state' not in session:
        return apology('State not found in session', 400)
    
    state = session['state']
    flow = Flow.from_client_config(
        {
            "web": {
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": [url_for('oauth2callback', _external=True)],
            }
        },
        scopes=['https://www.googleapis.com/auth/calendar'],
        state=state,
        redirect_uri=url_for('oauth2callback', _external=True)
    )

    try:
        app.logger.info("Attempting to fetch token")
        flow.fetch_token(authorization_response=request.url, method='POST')
        app.logger.info("Token fetched successfully")
    except Exception as e:
        print(f"Error fetching token: {str(e)}")
        return f"An error occurred while fetching the token: {str(e)}", 400

    try:
        credentials = flow.credentials
        session['credentials'] = credentials_to_dict(credentials)
    except Exception as e:
        print(f"Error saving credentials: {str(e)}")
        return f"An error occurred while saving credentials: {str(e)}", 400

    # Redirect to calendar creation
    return redirect(url_for('create_calendar_route'))

def credentials_to_dict(credentials):
    return {
        'token': credentials.token,
        'refresh_token': credentials.refresh_token,
        'token_uri': credentials.token_uri,
        'client_id': credentials.client_id,
        'client_secret': credentials.client_secret,
        'scopes': credentials.scopes
    }

@app.route('/create_calendar')
def create_calendar_route():
    # Check if credentials are in the session
    if 'credentials' not in session:
        return redirect(url_for('authorize'))

    # Load credentials from the session
    credentials = Credentials(**session['credentials'])

    # Refresh the token if expired
    if credentials.expired and credentials.refresh_token:
        request_session = google.auth.transport.requests.Request()
        credentials.refresh(request_session)
        session['credentials'] = credentials_to_dict(credentials)

    # Load the DataFrame from the session
    df_json = session.get('df')
    if not df_json:
        return apology('No data to create calendar', 400)
    df = pd.read_json(df_json, orient='split')

    # convert start and end date back to datetime objects
    df['Start_date'] = pd.to_datetime(df['Start_date'], format='ISO8601')
    df['End_date'] = pd.to_datetime(df['End_date'], format='ISO8601')

    # Ensure dates are timezone-aware and in Pacific Time
    pacific = ZoneInfo('America/Los_Angeles')
    df['Start_date'] = df['Start_date'].dt.tz_localize(pacific)
    df['End_date'] = df['End_date'].dt.tz_localize(pacific)

    # retrieve the project name and address from the session
    project_name = session.get('project_name', 'Unnamed Project')
    project_address = session.get('project_address', '')


    # Call the create_calendar function from helpers.py
    result = create_calendar(df, credentials, summary=project_name, location=project_address)

    # Render a template or return a response
    table_html = df.to_html(index=False)
    return render_template('dataframev2.html', table_html=table_html)


@app.errorhandler(405)
def method_not_allowed(e):
    return apology('Method not allowed', 405)

if __name__ == '__main__':
    app.run(debug=True, ssl_context='adhoc')