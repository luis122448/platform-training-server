#!/bin/bash
# Description: Install the application for development

# Create environment variables file
touch .env

# Install python and pip
sudo apt-get install python3 python3-pip -y

# Install virtualenv
sudo apt-get install python3-venv -y

# Create a virtual environment
python3 -m venv .venv

# Activate the virtual environment
source .venv/bin/activate

# Install the dependencies
pip install -r requirements.txt

# Install SQLite
sudo apt-get install sqlite3 -y