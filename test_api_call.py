"""
Quick script to verify your OpenWeatherMap API key works.

Usage:
- Copy .env.example to .env and fill in OPENWEATHER_API_KEY.
- Run: python test_api_call.py
"""

import os
import sys
from typing import Any, Dict

import requests
from dotenv import load_dotenv


def fetch_weather(city: str) -> Dict[str, Any]:
    """Call OpenWeatherMap for one city and return parsed JSON."""
    load_dotenv()  # Loads OPENWEATHER_API_KEY from .env in this folder.
    api_key = os.getenv("OPENWEATHER_API_KEY")
    if not api_key:
        raise RuntimeError(
            "Missing OPENWEATHER_API_KEY. Copy .env.example to .env and set your key."
        )

    base_url = "https://api.openweathermap.org/data/2.5/weather"
    params = {
        "q": f"{city},US",  # city name plus country code helps disambiguate
        "appid": api_key,
        "units": "imperial",  # Fahrenheit
    }
    # Make the HTTP GET request to the external API.
    response = requests.get(base_url, params=params, timeout=10)

    # If the request failed (e.g., 401 key invalid, 404 city not found), raise.
    response.raise_for_status()
    return response.json()


def format_weather(data: Dict[str, Any]) -> str:
    """Extract the fields we care about and format them for printing."""
    name = data.get("name", "Unknown")
    main = data.get("main", {})
    weather_list = data.get("weather", [{}])
    description = weather_list[0].get("description", "No description")
    return (
        f"City: {name}\n"
        f"Temp: {main.get('temp', '?')} °F\n"
        f"Feels like: {main.get('feels_like', '?')} °F\n"
        f"Humidity: {main.get('humidity', '?')}%\n"
        f"Description: {description}"
    )


if __name__ == "__main__":
    city = "Seattle"
    try:
        weather_json = fetch_weather(city)
        print("Raw JSON from API (trimmed):")
        # Print only a few keys to keep output readable.
        print(
            {
                "name": weather_json.get("name"),
                "main": weather_json.get("main"),
                "weather": weather_json.get("weather"),
                "cod": weather_json.get("cod"),
            }
        )
        print("\nFormatted output:")
        print(format_weather(weather_json))
    except requests.HTTPError as http_err:
        # Handles bad API key, missing city, etc.
        print(f"API returned an error: {http_err.response.status_code} {http_err}")
        print("Response body:", http_err.response.text)
        sys.exit(1)
    except Exception as exc:
        print(f"Error: {exc}")
        sys.exit(1)
