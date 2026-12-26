"""Weather for a location the user explicitly shared with the phone.

Coordinates are sent only to Open-Meteo (no API key, no account) and only when Cerys calls the tool
after the user attached a location to a message. The result is formatted for speaking.
"""
import httpx

from .. import net_log
from . import Tool, ToolError, register

URL = "https://api.open-meteo.com/v1/forecast"
CODES = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast",
    45: "foggy", 48: "freezing fog", 51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "freezing drizzle", 57: "heavy freezing drizzle", 61: "light rain", 63: "rain",
    65: "heavy rain", 66: "freezing rain", 67: "heavy freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "violent showers", 85: "light snow showers",
    86: "snow showers", 95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail",
}


def _code(n) -> str:
    return CODES.get(int(n or 0), "mixed weather")


async def get_weather(latitude: float, longitude: float) -> str:
    lat, lon = float(latitude), float(longitude)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ToolError("latitude/longitude are out of range")
    params = {
        "latitude": lat, "longitude": lon,
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,precipitation",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "timezone": "auto", "forecast_days": 2,
        "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "precipitation_unit": "inch",
    }
    ok = False
    try:
        async with httpx.AsyncClient(timeout=12, trust_env=False) as c:
            r = await c.get(URL, params=params)
            r.raise_for_status()
            data = r.json()
        ok = True
    except httpx.HTTPError as e:
        raise ToolError(f"weather service unavailable ({type(e).__name__})")
    finally:
        net_log.request(URL, "cerys.weather", len(str(httpx.QueryParams(params))), ok)
    try:
        cur = data["current"]
        daily = data["daily"]
        lines = [
            f"Right now: {round(cur['temperature_2m'])}°F (feels like {round(cur['apparent_temperature'])}°F), "
            f"{_code(cur['weather_code'])}, wind {round(cur['wind_speed_10m'])} mph, "
            f"precipitation {cur['precipitation']} in.",
        ]
        for i, day in enumerate(daily["time"][:2]):
            label = "Today" if i == 0 else "Tomorrow"
            lines.append(f"{label}: {_code(daily['weather_code'][i])}, high {round(daily['temperature_2m_max'][i])}°F, "
                         f"low {round(daily['temperature_2m_min'][i])}°F, "
                         f"{round(daily['precipitation_probability_max'][i] or 0)}% chance of precipitation.")
        return "\n".join(lines)
    except (KeyError, IndexError, TypeError, ValueError):
        raise ToolError("weather service returned an unexpected answer")


register(Tool(
    name="get_weather",
    description="Current weather and the two-day forecast for a latitude/longitude. Use this when the user shared a location with the message (look for [shared location: …]) and asks about the weather here.",
    parameters={"type": "object", "properties": {
        "latitude": {"type": "number", "description": "Latitude from the shared location"},
        "longitude": {"type": "number", "description": "Longitude from the shared location"},
    }, "required": ["latitude", "longitude"]},
    handler=get_weather,
    status="Checking the weather",
    summarize=lambda a, r: "Checked the weather" if not r.startswith("Error") else "",
))
