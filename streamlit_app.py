"""
Streamlit frontend that calls the FastAPI backend to fetch weather.

Run backend in one terminal:
  uvicorn main:app --reload

Run this frontend in another terminal:
  streamlit run streamlit_app.py
"""

import requests
import streamlit as st

# Backend URL (adjust if backend runs elsewhere)
BACKEND_URL = "http://localhost:8000/weather"

# Predefined list of U.S. state capitals for the dropdown.
CITIES = [
    "Montgomery, AL",
    "Juneau, AK",
    "Phoenix, AZ",
    "Little Rock, AR",
    "Sacramento, CA",
    "Denver, CO",
    "Hartford, CT",
    "Dover, DE",
    "Tallahassee, FL",
    "Atlanta, GA",
    "Honolulu, HI",
    "Boise, ID",
    "Springfield, IL",
    "Indianapolis, IN",
    "Des Moines, IA",
    "Topeka, KS",
    "Frankfort, KY",
    "Baton Rouge, LA",
    "Augusta, ME",
    "Annapolis, MD",
    "Boston, MA",
    "Lansing, MI",
    "Saint Paul, MN",
    "Jackson, MS",
    "Jefferson City, MO",
    "Helena, MT",
    "Lincoln, NE",
    "Carson City, NV",
    "Concord, NH",
    "Trenton, NJ",
    "Santa Fe, NM",
    "Albany, NY",
    "Raleigh, NC",
    "Bismarck, ND",
    "Columbus, OH",
    "Oklahoma City, OK",
    "Salem, OR",
    "Harrisburg, PA",
    "Providence, RI",
    "Columbia, SC",
    "Pierre, SD",
    "Nashville, TN",
    "Austin, TX",
    "Salt Lake City, UT",
    "Montpelier, VT",
    "Richmond, VA",
    "Olympia, WA",
    "Charleston, WV",
    "Madison, WI",
    "Cheyenne, WY",
    "Washington, DC",
]


st.set_page_config(page_title="Simple Weather", page_icon="⛅")
st.title("Simple Weather")
st.write("Pick a U.S. state capital or enter a ZIP code to see current conditions.")

city = st.selectbox("Choose a state capital (city name lookup)", CITIES, index=0)
zip_input = st.text_input("...or enter a US ZIP code (5 digits)", "")

if st.button("Get Weather"):
    # Choose lookup method: ZIP takes priority if provided and valid.
    params: dict[str, str] = {}
    zip_clean = zip_input.strip()
    if zip_clean:
        if not zip_clean.isdigit() or len(zip_clean) not in (5, 9):
            st.error("Please enter a numeric ZIP (5 or 9 digits).")
            st.stop()
        params["zip"] = zip_clean
    else:
        params["city"] = city

    try:
        with st.spinner("Contacting backend..."):
            # Browser -> FastAPI -> OpenWeatherMap -> FastAPI -> Browser.
            resp = requests.get(BACKEND_URL, params=params, timeout=10)
        if resp.status_code != 200:
            st.error(f"Backend error: {resp.text}")
        else:
            data = resp.json()
            st.subheader(f"Weather for {data.get('city', params.get('city', params.get('zip')))}")
            col1, col2 = st.columns(2)
            col1.metric("Temperature (°F)", data.get("temperature_f"))
            col1.metric("Feels Like (°F)", data.get("feels_like_f"))
            col2.metric("Humidity (%)", data.get("humidity"))
            st.write(f"Description: {data.get('description')}")
    except requests.RequestException as exc:
        st.error(f"Could not reach backend: {exc}")
