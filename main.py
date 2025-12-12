"""
FastAPI backend that proxies requests to OpenWeatherMap.

Run: uvicorn main:app --reload
Endpoint: GET /weather?city=Seattle
"""

import os
from typing import Any, Dict

import requests
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

load_dotenv()  # Load OPENWEATHER_API_KEY from .env when the server starts.

app = FastAPI(title="Weather Proxy API")

# Allow local Streamlit frontend to call this API.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def call_openweather(city: str | None = None, zip_code: str | None = None) -> Dict[str, Any]:
    """Call OpenWeatherMap and return parsed JSON or raise HTTPException."""
    api_key = os.getenv("OPENWEATHER_API_KEY")
    if not api_key:
        raise HTTPException(
            status_code=500,
            detail="Server is missing OPENWEATHER_API_KEY. Set it in .env.",
        )

    if not city and not zip_code:
        raise HTTPException(
            status_code=400, detail="Provide either city or zip to call the API."
        )

    base_url = "https://api.openweathermap.org/data/2.5/weather"
    # Use ZIP if provided, otherwise city name.
    if zip_code:
        params = {"zip": f"{zip_code},US", "appid": api_key, "units": "imperial"}
    else:
        params = {"q": f"{city},US", "appid": api_key, "units": "imperial"}
    try:
        response = requests.get(base_url, params=params, timeout=10)
    except requests.RequestException as exc:
        # Network or timeout error reaching OpenWeatherMap.
        raise HTTPException(status_code=502, detail=f"Upstream error: {exc}") from exc

    # Handle typical API errors with friendly messages.
    if response.status_code == 401:
        raise HTTPException(
            status_code=502,
            detail="OpenWeatherMap rejected the API key. Check OPENWEATHER_API_KEY.",
        )
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="City not found.")
    if response.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail=f"OpenWeatherMap error {response.status_code}: {response.text}",
        )

    return response.json()


@app.get("/weather")
def get_weather(
    city: str | None = Query(
        None, description="City name, e.g., Seattle (use this OR zip)"
    ),
    zip_code: str | None = Query(
        None,
        alias="zip",
        description="US ZIP code, e.g., 94103 (use this OR city)",
    ),
):
    """
    Proxy endpoint: Browser -> FastAPI -> OpenWeatherMap -> FastAPI -> Browser.
    Accepts a city OR a zip, calls OpenWeatherMap, and returns trimmed JSON fields.
    """
    # Require at least one of city or zip.
    if not city and not zip_code:
        raise HTTPException(
            status_code=400, detail="Provide either city or zip query parameter."
        )

    # Prefer ZIP if provided, otherwise use city.
    target = zip_code.strip() if zip_code else city.strip()

    # Build a fallback label for display if API doesn't return a name.
    lookup_label = f"ZIP {target}" if zip_code else target

    data = (
        call_openweather(zip_code=target)
        if zip_code
        else call_openweather(city=target)
    )
    main = data.get("main", {})
    weather_list = data.get("weather", [{}])
    description = weather_list[0].get("description", "No description")

    # Return only the fields we care about to the frontend.
    return {
        "city": data.get("name", lookup_label),
        "temperature_f": main.get("temp"),
        "feels_like_f": main.get("feels_like"),
        "humidity": main.get("humidity"),
        "description": description,
    }
