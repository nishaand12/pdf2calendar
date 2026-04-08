# helpers.py
import pdfplumber
import pandas as pd
import re
from datetime import timedelta, timezone
from flask import redirect, render_template
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
import json
import logging
from zoneinfo import ZoneInfo

def extract_text_from_pdf(pdf_path):
    all_text = ""
    
# find text excluding the footer
    with pdfplumber.open(pdf_path) as pdf:
    # choose page range from which to read text content
    # we want page_num to be the page number and page is the page object
        for page_num, page in enumerate(pdf.pages, start=1):
            # Define the cropping box to exclude the footer
            crop_box = (0, 0, page.width, page.height * 0.95)
            cropped_page = page.within_bbox(crop_box)
            page_text = cropped_page.extract_text()

            if page_text:
                all_text += page_text + "\n"
                
    
    # split the lines in the given text
    lines = all_text.splitlines()

    # find the index of "Subtotal"
    subtotal_index = None
    for idx, line in enumerate(lines):
        if "subtotal" in line.lower():
            subtotal_index = idx
            break

    if subtotal_index is not None:
        lines = lines[:subtotal_index + 1]
    else:
        raise ValueError("Subtotal not found in the provided document")

    # extract the lines that end with "included"
    included_lines = [line for line in lines if re.findall(r'.*included\s*$', line, re.IGNORECASE)]
    if not included_lines:
        raise ValueError("Included lines not found in the provided document")

    # initialize project name and address variables
    project_name = None
    project_address = None

    # extract the project name and address from the included lines
    project_line_index = None
    for idx, line in enumerate(lines):
        if "project" in line.lower():
            project_line_index = idx
            break

    if project_line_index is not None:
        try:
            # extract the line immediately after "project" for project_name
            project_name = lines[project_line_index + 1].strip()
            # extract the next two lines for project_address
            project_address = ' '.join([
                lines[project_line_index + 2].strip(),
                lines[project_line_index + 3].strip()
            ])
        except IndexError:
            raise ValueError("Project name or address not found in the provided document")
    else:
        raise ValueError("Project keyword not found in the provided document")

    #initialize a list to hold our dictionaries of line items
    data_list = []
    #iterate over the included lines to capture names and descriptions
    for i in range(len(included_lines)):
        name = included_lines[i].strip()
        #for the lines before the last line, get the data
        if i < len(included_lines) - 1:
            start_idx = all_text.find(included_lines[i]) + len(included_lines[i])
            end_idx = all_text.find(included_lines[i + 1])
            description = all_text[start_idx:end_idx].strip()
        #for the last line, get the data up to "subtotal" or end of text
        else:
            start_idx = all_text.find(included_lines[i]) + len(included_lines[i])
            if subtotal_index is not None:
                subtotal_line = lines[subtotal_index]
                subtotal_start = all_text.find(subtotal_line)
                description = all_text[start_idx:subtotal_start].strip()
            else:
                description = all_text[start_idx:].strip()

        # add the extracted name and description to the dictionary
        current_dict = {
            "Name": name,
            "Description": description
        }
        # append the current dictionary to the list of items
        data_list.append(current_dict)
    
    #turn the data list into a dataframe
    df = pd.DataFrame(data_list, columns=['Name', 'Description'])
    df['Name'] = df['Name'].str.replace('included', '', case=False, regex=True).str.strip()
    return df, project_name, project_address

def add_dates(df, start_date):
    # Ensure start_date is timezone-naive
    if start_date.tzinfo is not None:
        start_date = start_date.replace(tzinfo=None)

    # Initialize the columns
    df['Start_date'] = pd.NaT
    df['End_date'] = pd.NaT
    df['Attendees'] = None  # Initialize as needed

    # Loop through the dataframe to assign Start_date and End_date
    for i in range(len(df)):
        # Set the time of start_date to 09:00:00
        start_date = start_date.replace(hour=9, minute=0, second=0, microsecond=0)
        df.at[i, 'Start_date'] = start_date

        # Calculate end date as start_date + 2 weeks
        end_date = start_date + timedelta(weeks=2)
        # Set the end_date to 17:00:00
        end_date = end_date.replace(hour=17, minute=0, second=0, microsecond=0)
        df.at[i, 'End_date'] = end_date

        # Update start_date for the next row: End_date + 1 day
        start_date = end_date + timedelta(days=1)
        # Ensure the updated start_date is timezone-naive
        start_date = start_date.replace(tzinfo=None)

    # Return the dataframe with naive datetime objects
    return df


def match_line_items(df, file_path='item_library.json'):
    # Configure logging
    logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
    
    # Ensure 'Start_date' and 'End_date' are in datetime format
    df['Start_date'] = pd.to_datetime(df['Start_date'])
    df['End_date'] = pd.to_datetime(df['End_date'])

    # Open the JSON library and load it
    with open(file_path, 'r') as f:
        library = json.load(f)

    # Initialize the 'Attendees' column if it doesn't exist
    if 'Attendees' not in df.columns:
        df['Attendees'] = ''

    # Identify all synchronization groups
    synchronize_groups = {}
    for item_name, item in library.items():
        group = item.get('synchronize_group')
        if group:
            if group not in synchronize_groups:
                synchronize_groups[group] = []
            synchronize_groups[group].append(item_name)

    # Track processed synchronization group rows to avoid reprocessing
    processed_group_indices = set()

    # Initialize last_end_date to the earliest Start_date in the DataFrame
    if not df.empty:
        last_end_date = df['Start_date'].min() - pd.Timedelta(days=1)
        logging.info(f"Initialized last_end_date to {last_end_date}")
    else:
        raise ValueError("The DataFrame is empty.")

    # Iterate through the DataFrame row by row
    for index, row in df.iterrows():
        if index in processed_group_indices:
            continue  # Skip already processed group rows

        # Check if the row is part of any synchronization group
        group_name = None
        for grp_name, group_items in synchronize_groups.items():
            for item in group_items:
                if re.match(library[item]['pattern'], row['Name'], re.IGNORECASE):
                    group_name = grp_name
                    break
            if group_name:
                break

        if group_name:
            # Find all unprocessed rows in this synchronization group
            group_items = synchronize_groups[group_name]
            group_pattern = '|'.join([library[item]['pattern'] for item in group_items])
            matching_rows = df['Name'].str.contains(group_pattern, regex=True, flags=re.IGNORECASE, na=False)
            group_indices = df[matching_rows & (~df.index.isin(processed_group_indices))].index.tolist()

            if not group_indices:
                continue  # No matching rows for this group

            logging.info(f"Processing synchronization group '{group_name}' with indices: {group_indices}")

            # Determine the common start_date for the group
            # It should be one day after the last_end_date
            group_start = last_end_date + pd.Timedelta(days=1)
            logging.info(f"Group '{group_name}' start_date set to {group_start}")

            # Determine the maximum duration in the group
            max_duration_days = max([library[item]['duration_days'] for item in group_items])
            group_end = group_start + pd.Timedelta(days=max_duration_days)
            logging.info(f"Group '{group_name}' end_date set to {group_end}")

            # Assign the common start and end dates to all matching rows
            df.loc[group_indices, 'Start_date'] = group_start.replace(hour=9, minute=0, second=0, microsecond=0)
            df.loc[group_indices, 'End_date'] = group_end.replace(hour=17, minute=0, second=0, microsecond=0)

            # Assign attendees for each row as per the library
            for grp_idx in group_indices:
                grp_row = df.loc[grp_idx]
                for item_name in group_items:
                    item = library[item_name]
                    if re.match(item['pattern'], grp_row['Name'], re.IGNORECASE):
                        if 'attendees' in item and item['attendees']:
                            df.at[grp_idx, 'Attendees'] = ', '.join(item['attendees'])
                            logging.info(f"Assigned attendees to index {grp_idx}: {df.at[grp_idx, 'Attendees']}")
                        break  # Assuming one match per row

            # Update the last_end_date
            last_end_date = group_end
            logging.info(f"Updated last_end_date to {last_end_date}")

            # Mark these indices as processed
            processed_group_indices.update(group_indices)

        else:
            # Process individual (non-synchronized) items, excluding 'Default'
            matched = False
            for item_name, item in library.items():
                if 'synchronize_group' in item:
                    continue  # Skip synchronization groups
                if item_name == "Default":
                    continue  # Skip 'Default' for now
                if re.match(library[item_name]['pattern'], row['Name'], re.IGNORECASE):
                    matched = True
                    logging.info(f"Row {index} matched to '{item_name}'")

                    # Determine the start_date as one day after last_end_date
                    start_date = last_end_date + pd.Timedelta(days=1)
                    start_date = start_date.replace(hour=9, minute=0, second=0, microsecond=0)
                    logging.info(f"Row {index} start_date set to {start_date}")

                    # Assign end_date based on duration
                    end_date = start_date + pd.Timedelta(days=item['duration_days'])
                    end_date = end_date.replace(hour=17, minute=0, second=0, microsecond=0)
                    df.at[index, 'Start_date'] = start_date
                    df.at[index, 'End_date'] = end_date

                    # Assign attendees if any
                    if 'attendees' in item and item['attendees']:
                        df.at[index, 'Attendees'] = ', '.join(item['attendees'])
                        logging.info(f"Assigned attendees to index {index}: {df.at[index, 'Attendees']}")

                    # Update the last_end_date
                    last_end_date = end_date
                    logging.info(f"Updated last_end_date to {last_end_date}")
                    break  # Assuming one match per row

            if not matched:
                # Apply Default settings if no pattern matches
                default_item = library.get("Default", {})
                duration_days = default_item.get("duration_days", 14)
                attendees = default_item.get("attendees", [])

                logging.info(f"Row {index} did not match any specific item. Applying Default settings.")

                # Determine the start_date as one day after last_end_date
                start_date = last_end_date + pd.Timedelta(days=1)
                start_date = start_date.replace(hour=9, minute=0, second=0, microsecond=0)
                logging.info(f"Row {index} default start_date set to {start_date}")

                # Assign end_date based on duration
                end_date = start_date + pd.Timedelta(days=duration_days)
                end_date = end_date.replace(hour=17, minute=0, second=0, microsecond=0)
                df.at[index, 'Start_date'] = start_date
                df.at[index, 'End_date'] = end_date

                # Assign attendees if any
                if attendees:
                    df.at[index, 'Attendees'] = ', '.join(attendees)
                    logging.info(f"Assigned default attendees to index {index}: {df.at[index, 'Attendees']}")

                # Update the last_end_date
                last_end_date = end_date
                logging.info(f"Updated last_end_date to {last_end_date}")

    # After processing all specific items, you can handle any remaining 'Default' items if necessary
    return df


def add_material_reminders(df, file_path='item_library.json'):
    """
    Add material reminder events to the dataframe based on the 'material_reminder' value in the item library,
    skipping the first (default) item in the library. Reminder rows are inserted directly above their referenced rows.
    """
    # Set up independent logger for this function
    logger = logging.getLogger('material_reminders')
    logger.setLevel(logging.DEBUG)
    
    # Create file handler if it doesn't exist
    if not logger.handlers:
        fh = logging.FileHandler('material_reminders.log')
        fh.setLevel(logging.DEBUG)
        formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        fh.setFormatter(formatter)
        logger.addHandler(fh)
    
    logger.debug("=== Starting add_material_reminders function ===")
    logger.debug(f"Input dataframe shape: {df.shape}")
    logger.debug(f"Input dataframe contents:\n{df.to_string()}")
    
    # Load the item library
    try:
        with open(file_path, 'r') as f:
            item_library = json.load(f)
            logger.debug(f"Loaded item library: {json.dumps(item_library, indent=2)}")
    except Exception as e:
        logger.error(f"Error loading item library: {str(e)}")
        raise

    # Create a copy of the dataframe to work with
    df_copy = df.copy()
    
    # Ensure dates are datetime
    df_copy['Start_date'] = pd.to_datetime(df_copy['Start_date'])
    df_copy['End_date'] = pd.to_datetime(df_copy['End_date'])
    
    # Initialize list to store tuples of (insert_position, reminder_row)
    reminders_to_insert = []
    
    # Process each row
    for index, row in df_copy.iterrows():
        logger.debug(f"\nProcessing row {index}:")
        logger.debug(f"Row contents: {row.to_dict()}")
        
        # Try to find a match, skipping the first item
        matched = False
        for i, (item_name, item) in enumerate(item_library.items()):
            # Skip the first item (i == 0)
            if i == 0:
                logger.debug("Skipping first (default) item in library")
                continue
                
            pattern = item.get('pattern', '')
            logger.debug(f"Checking pattern '{pattern}' against '{row['Name']}'")
            
            if re.match(pattern, row['Name'], re.IGNORECASE):
                logger.debug(f"Found match with {item_name}")
                logger.debug(f"Item details: {json.dumps(item, indent=2)}")
                matched = True
                
                if 'material_reminder' in item:
                    try:
                        reminder_days = int(item['material_reminder'])
                        logger.debug(f"Creating reminder {reminder_days} days before {row['Start_date']}")
                        
                        reminder_start = row['Start_date'] - timedelta(days=reminder_days)
                        reminder_end = reminder_start + timedelta(hours=1)
                        
                        # Create reminder row with all columns from original row
                        reminder_row = row.copy()
                        # Update specific fields
                        reminder_row['Name'] = f"Material reminder for {row['Name']}"
                        reminder_row['Description'] = f"Reminder to order materials for {row['Name']}"
                        reminder_row['Start_date'] = reminder_start
                        reminder_row['End_date'] = reminder_end
                        reminder_row['Attendees'] = ''  # Set attendees to blank string
                        
                        logger.debug(f"Created reminder row: {reminder_row.to_dict()}")
                        # Store the row with its insert position
                        reminders_to_insert.append((index, reminder_row))
                    except ValueError as e:
                        logger.error(f"Invalid material_reminder value: {str(e)}")
                        raise
                else:
                    logger.debug(f"No material_reminder found for {item_name}")
                break
        
        if not matched:
            logger.debug(f"No matching pattern found for '{row['Name']}'")
    
    # If we have new rows to insert
    if reminders_to_insert:
        logger.debug(f"Adding {len(reminders_to_insert)} new reminder rows")
        
        # Convert df_copy to list of rows for easier insertion
        rows_list = df_copy.to_dict('records')
        
        # Insert reminder rows at their specified positions
        # Sort in reverse order to maintain correct positions
        for insert_pos, reminder_row in sorted(reminders_to_insert, key=lambda x: x[0], reverse=True):
            logger.debug(f"Inserting reminder at position {insert_pos}")
            rows_list.insert(insert_pos, reminder_row.to_dict())
        
        # Create new dataframe from modified list
        result_df = pd.DataFrame(rows_list)
        logger.debug(f"Final dataframe shape: {result_df.shape}")
        logger.debug(f"Final dataframe contents:\n{result_df.to_string()}")
        return result_df
    else:
        logger.debug("No reminder rows created")
        logger.debug("Returning original dataframe")
        return df_copy

def create_calendar(df, creds, summary, location):
    # Step 1: Authenticate
    #SCOPES = ['https://www.googleapis.com/auth/calendar']
    try:
        service = build('calendar', 'v3', credentials=creds)
        # Step 2: Create a new Google Calendar
        calendar = {
            'summary': summary,
            'timeZone': 'America/Los_Angeles',
            'location': location
        }

        created_calendar = service.calendars().insert(body=calendar).execute()
        calendar_id = created_calendar['id']

        # Step 3: Add events from the DataFrame
        for index, row in df.iterrows():
            event = {
                'summary': row['Name'],
                'description': row['Description'],
                'location': location,
                'start': {
                    'dateTime': row['Start_date'].isoformat(),
                    'timeZone': 'America/Los_Angeles',
                },
                'end': {
                    'dateTime': row['End_date'].isoformat(),
                    'timeZone': 'America/Los_Angeles',
                },
                'reminders': {
                    'useDefault': False,
                    'overrides': [
                        {'method': 'email', 'minutes': 24 * 60},
                        {'method': 'popup', 'minutes': 10},
                    ],
                }
            }
            # try to add attendees only if there are attendees listed
            try:
                # Add attendees if there are any
                if pd.notnull(row['Attendees']) and row['Attendees'].strip():
                # Split the Attendees string into individual emails
                    emails = [email.strip() for email in row['Attendees'].replace(';',',').split(',')]
                    # Create the attendees list
                    event['attendees'] = [{'email': email} for email in emails]
            except Exception as e:
                return apology(f"Error adding attendees: {e}", 400)
            
            service.events().insert(calendarId=calendar_id, body=event).execute()
        
        print('Events created successfully!')
        return 'Calendar events created successfully'
    except HttpError as err:
        print(err)



def add_subcontractor_reminders(df, file_path='item_library.json'):
    """
    Add material reminder events to the dataframe based on the 'material_reminder' value in the item library,
    skipping the first (default) item in the library. Reminder rows are inserted directly above their referenced rows.
    """
    # Set up independent logger for this function
    logger = logging.getLogger('material_reminders')
    logger.setLevel(logging.DEBUG)
    
    # Create file handler if it doesn't exist
    if not logger.handlers:
        fh = logging.FileHandler('material_reminders.log')
        fh.setLevel(logging.DEBUG)
        formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        fh.setFormatter(formatter)
        logger.addHandler(fh)
    
    logger.debug("=== Starting add_material_reminders function ===")
    logger.debug(f"Input dataframe shape: {df.shape}")
    logger.debug(f"Input dataframe contents:\n{df.to_string()}")
    
    # Load the item library
    try:
        with open(file_path, 'r') as f:
            item_library = json.load(f)
            logger.debug(f"Loaded item library: {json.dumps(item_library, indent=2)}")
    except Exception as e:
        logger.error(f"Error loading item library: {str(e)}")
        raise

    # Create a copy of the dataframe to work with
    df_copy = df.copy()
    
    # Ensure dates are datetime
    df_copy['Start_date'] = pd.to_datetime(df_copy['Start_date'])
    df_copy['End_date'] = pd.to_datetime(df_copy['End_date'])
    
    # Initialize list to store tuples of (insert_position, reminder_row)
    reminders_to_insert = []
    
    # Process each row
    for index, row in df_copy.iterrows():
        logger.debug(f"\nProcessing row {index}:")
        logger.debug(f"Row contents: {row.to_dict()}")
        
        # Try to find a match, skipping the first item
        matched = False
        for i, (item_name, item) in enumerate(item_library.items()):
            # Skip the first item (i == 0)
            if i == 0:
                logger.debug("Skipping first (default) item in library")
                continue
                
            pattern = item.get('pattern', '')
            logger.debug(f"Checking pattern '{pattern}' against '{row['Name']}'")
            
            if re.match(pattern, row['Name'], re.IGNORECASE):
                logger.debug(f"Found match with {item_name}")
                logger.debug(f"Item details: {json.dumps(item, indent=2)}")
                matched = True
                
                if 'subcontractor_reminder' in item:
                    try:
                        reminder_days = int(item['subcontractor_reminder'])
                        logger.debug(f"Creating reminder {reminder_days} days before {row['Start_date']}")
                        
                        reminder_start = row['Start_date'] - timedelta(days=reminder_days)
                        reminder_end = reminder_start + timedelta(hours=1)
                        
                        # Create reminder row with all columns from original row
                        reminder_row = row.copy()
                        # Update specific fields
                        reminder_row['Name'] = f"Subcontractor reminder for {row['Name']}"
                        reminder_row['Description'] = f"Reminder to arrange subcontractor for {row['Name']}"
                        reminder_row['Start_date'] = reminder_start
                        reminder_row['End_date'] = reminder_end
                        reminder_row['Attendees'] = ''  # Set attendees to blank string
                        
                        logger.debug(f"Created reminder row: {reminder_row.to_dict()}")
                        # Store the row with its insert position
                        reminders_to_insert.append((index, reminder_row))
                    except ValueError as e:
                        logger.error(f"Invalid subcontractor_reminder value: {str(e)}")
                        raise
                else:
                    logger.debug(f"No subcontractor_reminder found for {item_name}")
                break
        
        if not matched:
            logger.debug(f"No matching pattern found for '{row['Name']}'")
    
    # If we have new rows to insert
    if reminders_to_insert:
        logger.debug(f"Adding {len(reminders_to_insert)} new reminder rows")
        
        # Convert df_copy to list of rows for easier insertion
        rows_list = df_copy.to_dict('records')
        
        # Insert reminder rows at their specified positions
        # Sort in reverse order to maintain correct positions
        for insert_pos, reminder_row in sorted(reminders_to_insert, key=lambda x: x[0], reverse=True):
            logger.debug(f"Inserting reminder at position {insert_pos}")
            rows_list.insert(insert_pos, reminder_row.to_dict())
        
        # Create new dataframe from modified list
        result_df = pd.DataFrame(rows_list)
        logger.debug(f"Final dataframe shape: {result_df.shape}")
        logger.debug(f"Final dataframe contents:\n{result_df.to_string()}")
        return result_df
    else:
        logger.debug("No reminder rows created")
        logger.debug("Returning original dataframe")
        return df_copy

def create_calendar(df, creds, summary, location):
    # Step 1: Authenticate
    #SCOPES = ['https://www.googleapis.com/auth/calendar']
    try:
        service = build('calendar', 'v3', credentials=creds)
        # Step 2: Create a new Google Calendar
        calendar = {
            'summary': summary,
            'timeZone': 'America/Los_Angeles',
            'location': location
        }

        created_calendar = service.calendars().insert(body=calendar).execute()
        calendar_id = created_calendar['id']

        # Step 3: Add events from the DataFrame
        for index, row in df.iterrows():
            event = {
                'summary': row['Name'],
                'description': row['Description'],
                'location': location,
                'start': {
                    'dateTime': row['Start_date'].isoformat(),
                    'timeZone': 'America/Los_Angeles',
                },
                'end': {
                    'dateTime': row['End_date'].isoformat(),
                    'timeZone': 'America/Los_Angeles',
                },
                'reminders': {
                    'useDefault': False,
                    'overrides': [
                        {'method': 'email', 'minutes': 24 * 60},
                        {'method': 'popup', 'minutes': 10},
                    ],
                }
            }
            # try to add attendees only if there are attendees listed
            try:
                # Add attendees if there are any
                if pd.notnull(row['Attendees']) and row['Attendees'].strip():
                # Split the Attendees string into individual emails
                    emails = [email.strip() for email in row['Attendees'].replace(';',',').split(',')]
                    # Create the attendees list
                    event['attendees'] = [{'email': email} for email in emails]
            except Exception as e:
                return apology(f"Error adding attendees: {e}", 400)
            
            service.events().insert(calendarId=calendar_id, body=event).execute()
        
        print('Events created successfully!')
        return 'Calendar events created successfully'
    except HttpError as err:
        print(err)

def apology(message, code=400):
    """Render message as an apology to user."""

    def escape(s):
        """
        Escape special characters.

        https://github.com/jacebrowning/memegen#special-characters
        """
        for old, new in [
            ("-", "--"),
            (" ", "-"),
            ("_", "__"),
            ("?", "~q"),
            ("%", "~p"),
            ("#", "~h"),
            ("/", "~s"),
            ('"', "''"),
        ]:
            s = s.replace(old, new)
        return s

    return render_template("apology.html", top=code, bottom=escape(message)), code