# use an official Python runtim as a parent image
FROM python:3.12-slim

#set the working directory in the container
WORKDIR /app

# copy the current directory contents into the container at /app
COPY . /app

# install any needed packages specified in requirements.txt
RUN pip install --upgrade pip
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Install Gunicorn
RUN pip install gunicorn

#make port 8000 available to the world outside this container
EXPOSE 8080

# define environment variables
ENV FLASK_APP=app.py
ENV FLASK_ENV=production

# run the application using Gunicorn
CMD ["gunicorn", "-w", "4", "-b", "0.0.0.0:8080", "app:app"]