FROM mcr.microsoft.com/playwright/python:v1.50.0-noble

WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install Playwright browsers
RUN playwright install chromium

# Copy application code
COPY tracker.py tracker_browser.py refresh_cookies.py discover_stores.py verify_via_search.py ./

# Config and cookies are mounted as volumes (see docker-compose.yml)
# .pw-profile is also mounted so cookies persist

CMD ["python", "tracker_browser.py", "--persistent", "--headless"]
