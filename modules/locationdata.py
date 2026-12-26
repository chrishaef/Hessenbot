# helper functions to use location data for the API for NOAA weather, FEMA iPAWS, and repeater data
# K7MHI Kelly Keeton 2024

import json # pip install json
import time
from geopy.geocoders import Nominatim # pip install geopy
import maidenhead as mh # pip install maidenhead
import requests # pip install requests
import bs4 as bs # pip install beautifulsoup4
from datetime import datetime
from modules.log import logger
import modules.settings as my_settings
import math
import csv
import os
import sqlite3

trap_list_location = ("whereami", "wx", "rlist", "howfar", "map", "loc",)

_place_name_cache: dict[tuple[float, float], tuple[float, str]] = {}
_geocode_cache: dict[str, tuple[float, object]] = {}
GEO_CACHE_MAX_ENTRIES = 500


def _bound_cache(cache: dict, max_entries: int = GEO_CACHE_MAX_ENTRIES) -> None:
    """Cache begrenzen: die Schlüssel stammen aus Nachrichtentext bzw. gemeldeten Positionen."""
    while len(cache) > max_entries:
        del cache[min(cache, key=lambda k: cache[k][0])]

_OPEN_METEO_GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"


def _valid_lat_lon(lat: float, lon: float):
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    if int(lat) == 0 and int(lon) == 0:
        return None
    return (lat, lon)


def parse_lat_lon_from_text(text: str):
    """Parse lat/lon from message text. Supports ``50.34 8.76``, ``50.34,8.76``, ``50,34 8,76``."""
    import re

    if not text or not str(text).strip():
        return None
    s = str(text).strip()

    # German decimals with whitespace separator: 50,34 8,76
    m = re.fullmatch(r"(-?\d+),(\d+)\s+(-?\d+),(\d+)", s)
    if m:
        try:
            lat = float(f"{m.group(1)}.{m.group(2)}")
            lon = float(f"{m.group(3)}.{m.group(4)}")
        except ValueError:
            return None
        return _valid_lat_lon(lat, lon)

    # Dot decimals with comma/semicolon separator: 50.34, 8.76
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*[,;]\s*(-?\d+(?:\.\d+)?)", s)
    if m:
        try:
            return _valid_lat_lon(float(m.group(1)), float(m.group(2)))
        except ValueError:
            return None

    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)", s)
    if m:
        try:
            return _valid_lat_lon(float(m.group(1)), float(m.group(2)))
        except ValueError:
            return None

    return None


def parse_maidenhead_from_text(text: str):
    """Parse Maidenhead locator (``JO40``, ``JO40AA``, ``JO40AA00``) → center lat/lon + normalized grid.

    Returns ``(lat, lon, grid_label)`` or ``None`` if not a valid locator.
    """
    import re

    if not text or not str(text).strip():
        return None
    s = str(text).strip().upper()
    # Optional prefixes used in FM/ham chat
    s = re.sub(r"^(?:GRID|LOCATOR|QTH|MH)\s*[:=]?\s*", "", s)
    s = s.replace(" ", "")

    # Field+square required (4); optional subsquare (6) and extended square (8)
    if not re.fullmatch(r"[A-R]{2}[0-9]{2}(?:[A-X]{2}(?:[0-9]{2})?)?", s):
        return None
    try:
        lat, lon = mh.to_location(s, center=True)
    except Exception as e:
        logger.debug(f"Location: maidenhead parse failed for {s!r}: {e}")
        return None
    valid = _valid_lat_lon(float(lat), float(lon))
    if not valid:
        return None
    return valid[0], valid[1], s


def geocode_place_name(name: str, country: str = "DE", max_age: float = 86400):
    """Forward-geocode a place name via Open-Meteo (cached). Returns (lat, lon, display_name)."""
    query = (name or "").strip()
    if not query:
        return None
    cache_key = f"{country.lower()}|{query.lower()}"
    now = time.time()
    cached = _geocode_cache.get(cache_key)
    if cached and (now - cached[0]) < max_age:
        return cached[1]

    params = {
        "name": query,
        "count": 1,
        "language": "de",
        "format": "json",
    }
    if country:
        params["countryCode"] = country
    try:
        resp = requests.get(_OPEN_METEO_GEOCODE_URL, params=params, timeout=8)
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results") or []
        if not results:
            if country:
                result = geocode_place_name(query, country="", max_age=max_age)
                _geocode_cache[cache_key] = (now, result)
                _bound_cache(_geocode_cache)
                return result
            _geocode_cache[cache_key] = (now, None)
            _bound_cache(_geocode_cache)
            return None
        hit = results[0]
        lat = float(hit["latitude"])
        lon = float(hit["longitude"])
        display = hit.get("name") or hit.get("admin1") or query
        admin = hit.get("admin1") or ""
        country_code = hit.get("country_code") or ""
        if admin and admin.lower() != str(display).lower():
            display = f"{display}, {admin}"
        elif country_code and country_code.upper() != "DE":
            display = f"{display} ({country_code.upper()})"
        result = (lat, lon, str(display))
        _geocode_cache[cache_key] = (now, result)
        return result
    except Exception as e:
        logger.debug(f"Location: geocode_place_name failed for {query!r}: {e}")
        _geocode_cache[cache_key] = (now, None)
        return None


def extract_location_arg(
    message: str,
    command_tokens=(),
    *,
    skip_numeric: bool = False,
) -> str:
    """Strip bang, command tokens and optional pure-digit tokens; return location query remainder."""
    text = (message or "").strip()
    if text.startswith("!"):
        text = text[1:].strip()
    tokens_l = {str(t).lower().rstrip("?") for t in (command_tokens or ())}
    out = []
    for part in text.replace("?", " ").split():
        pl = part.lower().rstrip("?")
        if pl in tokens_l:
            continue
        if skip_numeric and part.isdigit():
            continue
        out.append(part)
    return " ".join(out).strip()


def resolve_message_location(
    message: str,
    node_id,
    device_id: int = 1,
    *,
    command_tokens=(),
    skip_numeric: bool = False,
):
    """Resolve lat/lon from message args or node location.

    Returns ``(lat, lon, source, label)`` where source is one of
    ``arg-coords``, ``arg-grid``, ``arg-place``, ``gps``, ``missing``, or ``error``
    (then label is the error message and lat/lon are None).
    Never uses bot/config lat/lon as a stand-in for the node.
    """
    query = extract_location_arg(
        message or "",
        command_tokens,
        skip_numeric=skip_numeric,
    )

    if query:
        coords = parse_lat_lon_from_text(query)
        if coords:
            lat, lon = coords
            label = f"{lat:.2f}, {lon:.2f}"
            return lat, lon, "arg-coords", label

        grid = parse_maidenhead_from_text(query)
        if grid:
            lat, lon, grid_label = grid
            return lat, lon, "arg-grid", grid_label

        # Pure number left over (e.g. satpass NORAD already skipped) → node fallback
        if query.replace(" ", "").isdigit():
            query = ""
        else:
            geo = geocode_place_name(query)
            if not geo:
                return None, None, "error", f"Ort nicht gefunden: {query}"
            lat, lon, display = geo
            return lat, lon, "arg-place", display

    from modules.system import get_node_location_with_source

    result = get_node_location_with_source(node_id, device_id)
    if not result:
        return None, None, "missing", ""
    lat, lon, from_gps = result[0], result[1], result[2]
    if not from_gps or lat is None or lon is None:
        return None, None, "missing", ""
    return lat, lon, "gps", ""


def get_place_name(lat=0, lon=0, max_age: float = 86400) -> str:
    """Ortsname (Stadt/Ort) per Reverse-Geocoding; gecacht um API-Last zu begrenzen."""
    try:
        lat_f, lon_f = float(lat), float(lon)
    except (TypeError, ValueError):
        return "?"
    if int(lat_f) == 0 and int(lon_f) == 0:
        return "?"
    key = (round(lat_f, 3), round(lon_f, 3))
    now = time.time()
    cached = _place_name_cache.get(key)
    if cached and (now - cached[0]) < max_age:
        return cached[1]
    geolocator = Nominatim(user_agent="hessenbot-meshhessen")
    try:
        loc = geolocator.reverse(f"{lat_f}, {lon_f}", language="de", timeout=8)
        addr = loc.raw.get("address", {}) if loc else {}
        name = (
            addr.get("city")
            or addr.get("town")
            or addr.get("village")
            or addr.get("municipality")
            or addr.get("hamlet")
            or addr.get("county")
            or "?"
        )
        _place_name_cache[key] = (now, name)
        _bound_cache(_place_name_cache)
        return name
    except Exception as e:
        logger.debug(f"Location: get_place_name failed: {e}")
        return "?"


def where_am_i(lat=0, lon=0, short=False, zip=False, redacted=False):
    whereIam = ""
    grid = mh.to_maiden(float(lat), float(lon))
    location = lat, lon
    
    if int(float(lat)) == 0 and int(float(lon)) == 0:
        logger.error("Location: No GPS data, try sending location")
        return my_settings.NO_DATA_NOGPS
    
    # initialize Nominatim API
    geolocator = Nominatim(user_agent="mesh-bot")

    # Bot-Config-Koordinaten: nie Straße/Hausnummer preisgeben (auch nach Rundung auf 2 Dezimalstellen).
    use_redacted = bool(redacted)
    if not use_redacted:
        try:
            lat_f, lon_f = float(lat), float(lon)
            cfg_lat = float(my_settings.latitudeValue)
            cfg_lon = float(my_settings.longitudeValue)
            if (lat_f == cfg_lat and lon_f == cfg_lon) or (
                lat_f == round(cfg_lat, 2) and lon_f == round(cfg_lon, 2)
            ):
                use_redacted = True
        except (TypeError, ValueError):
            pass

    try:
        # Nomatim API call to get address
        if short:
            location = geolocator.reverse(lat + ", " + lon)
            address = location.raw['address']
            address_components = ['city', 'state', 'county', 'country']
            whereIam = (
                f"Ort: {address.get('city', address.get('town', ''))}. "
                f"Bundesland: {address.get('state', '')}. "
                f"Kreis: {address.get('county', '')}. "
                f"Land: {address.get('country', '')}."
            )
            return whereIam
        
        if zip:
            # return a string with zip code only
            location = geolocator.reverse(str(lat) + ", " + str(lon))
            whereIam = location.raw['address'].get('postcode', '')
            return whereIam
        
        location = geolocator.reverse(str(lat) + ", " + str(lon))
        address = location.raw['address']
        if use_redacted:
            # redacted address when no GPS / bot config location
            address_components = {
                'city': 'Ort',
                'town': 'Ort',
                'village': 'Ort',
                'state': 'Bundesland',
                'postcode': 'PLZ',
                'county': 'Kreis',
                'country': 'Land'
            }
            parts = []
            seen_labels = set()
            for component, label in address_components.items():
                if component not in address or label in seen_labels:
                    continue
                parts.append(f"{label}: {address[component]}")
                seen_labels.add(label)
            whereIam += ', '.join(parts)
        else:
            address_components = {
                'house_number': 'Nr',
                'road': 'Straße',
                'city': 'Ort',
                'state': 'Bundesland',
                'postcode': 'PLZ',
                'county': 'Kreis',
                'country': 'Land'
            }
            whereIam += ', '.join([f"{label}: {address.get(component, '')}" for component, label in address_components.items() if component in address])
            whereIam += f", Maidenhead: " + grid
        return whereIam
    except Exception as e:
        logger.debug("Location:Error fetching location data with whereami, likely network error")
        return my_settings.ERROR_FETCHING_DATA
    
def getRepeaterBook(lat=0, lon=0):
    grid = mh.to_maiden(float(lat), float(lon))
    data = []
    # check if in the US or not
    usapi ="https://www.repeaterbook.com/repeaters/prox_result.php?"
    elsewhereapi = "https://www.repeaterbook.com/row_repeaters/prox2_result.php?"
    if grid[:2] in ['CN', 'DN', 'EN', 'FN', 'CM', 'DM', 'EM', 'FM', 'DL', 'EL', 'FL']:
        repeater_url = usapi
        logger.debug("Location: Fetching repeater data from RepeaterBook US API for grid " + grid)
    else:
        repeater_url = elsewhereapi
        logger.debug("Location: Fetching repeater data from RepeaterBook International API for grid " + grid)
    
    repeater_url += f"city={grid}&lat=&long=&distance=50&Dunit=m&band%5B%5D=4&band%5B%5D=16&freq=&call=&mode%5B%5D=1&mode%5B%5D=2&mode%5B%5D=4&mode%5B%5D=64&status_id=1&use=%25&use=OPEN&order=distance_calc%2C+state_id+ASC"
    
    try:
        msg = ''
        user_agent = {'User-agent': 'Mozilla/5.0'}
        response = requests.get(repeater_url, headers=user_agent, timeout=my_settings.urlTimeoutSeconds)
        # Fail early on bad HTTP status
        if response.status_code != 200:
            logger.error(f"Location:Error fetching repeater data from {repeater_url} with status code {response.status_code}")
            return my_settings.ERROR_FETCHING_DATA

        soup = bs.BeautifulSoup(response.text, 'html.parser')
        # match the repeater table by presence of the "sortable" class (class order/extra classes may vary)
        table = soup.select_one('table.sortable')
        if table is not None:
            cells = table.find_all('td')
            data = []
            for i in range(0, len(cells), 11):
                if i + 10 < len(cells):  #avoid IndexError
                    repeater = {
                        'frequency': cells[i].text.strip() if i < len(cells) else 'N/A',
                        'offset': cells[i + 1].text.strip() if i + 1 < len(cells) else 'N/A',
                        'tone': cells[i + 2].text.strip() if i + 2 < len(cells) else 'N/A',
                        'call_sign': cells[i + 3].text.strip() if i + 3 < len(cells) else 'N/A',
                        'location': cells[i + 4].text.strip() if i + 4 < len(cells) else 'N/A',
                        'state': cells[i + 5].text.strip() if i + 5 < len(cells) else 'N/A',
                        'use': cells[i + 6].text.strip() if i + 6 < len(cells) else 'N/A',
                        'mode': cells[i + 7].text.strip() if i + 7 < len(cells) else 'N/A',
                        'distance': cells[i + 8].text.strip() if i + 8 < len(cells) else 'N/A',
                        'direction': cells[i + 9].text.strip() if i + 9 < len(cells) else 'N/A'
                    }
                    data.append(repeater)
        else:
            # No table found — could be legitimately no data or markup change.
            logger.debug("Location: No repeater table found on RepeaterBook page, scraping failed or no data for region.")
            msg = "No Data for your Region"
    except Exception as e:
        msg = "No repeaters found 😔"
    # Limit the output to the first 4 repeaters
    for repeater in data[:4]:
        tmpTone = repeater['tone'].replace(" /", "")
        msg += f"{repeater['call_sign']}📶{repeater['frequency']}{repeater['offset']},{tmpTone}.{repeater['mode']}"
        if repeater != data[:4][-1]: msg += '\n'
    return msg

def getArtSciRepeaters(lat=0, lon=0):
    # UK api_url = "https://api-beta.rsgb.online/all/systems"
    #grid = mh.to_maiden(float(lat), float(lon))
    repeaters = []
    zipCode = where_am_i(lat, lon, zip=True)
    if zipCode == my_settings.NO_DATA_NOGPS or zipCode == my_settings.ERROR_FETCHING_DATA:
        return zipCode

    if zipCode.isnumeric():
        try:
            artsci_url = f"http://www.artscipub.com/mobile/showstate.asp?zip={zipCode}"
            response = requests.get(artsci_url, timeout=my_settings.urlTimeoutSeconds)
            if response.status_code!=200:
                logger.error(f"Location:Error fetching data from {artsci_url} with status code {response.status_code}")
            soup = bs.BeautifulSoup(response.text, 'html.parser')
            # results needed xpath is /html/body/table[2]/tbody/tr/td/table/tbody/tr[2]/td/table
            table = soup.find_all('table')[1]
            rows = table.find_all('tr')
            for row in rows:
                cols = row.find_all('td')
                cols = [ele.text.strip() for ele in cols]
                # if no elements have the word 'located' then append
                if not any('located' in ele for ele in cols):
                    if not any('Location' in ele for ele in cols):
                        repeaters.append([ele for ele in cols if ele])
        except Exception as e:
            logger.error(f"Error fetching data from {artsci_url}: {e}")

    if repeaters != []:
        msg = f"Found:{len(repeaters)} in {zipCode}\n"
        for repeater in repeaters:
            # format is ['City', 'Frequency', 'Offset', 'PL', 'Call', 'Notes']
            # there might be missing elements or only one element
            if len(repeater) == 2:
                msg += f"Freq:{repeater[1]}"
            elif len(repeater) == 3:
                msg += f"Freq:{repeater[1]}, PL:{repeater[2]}"
            elif len(repeater) == 4:
                msg += f"Freq:{repeater[1]}, PL:{repeater[2]}, ID: {repeater[3]}"
            elif len(repeater) == 5:
                msg += f"Freq:{repeater[1]}, PL:{repeater[2]}, ID:{repeater[3]}"
            elif len(repeater) == 6:
                msg += f"Freq:{repeater[1]}, PL:{repeater[2]}, ID:{repeater[3]}. {repeater[5]}"
            if repeater != repeaters[-1]:
                msg += "\n"
    else:
        msg = f"no results.. sorry"
    return msg

howfarDB = {}
def distance(lat=0,lon=0,nodeID=0, reset=False):
    # part of the howfar function, calculates the distance between two lat/lon points
    msg = ""
    dupe = False
    location = lat,lon
    r = 6371 # Radius of earth in kilometers # haversine formula
    
    if lat == 0 and lon == 0:
        return my_settings.NO_DATA_NOGPS
    if nodeID == 0:
        return "Keine Knoten-ID angegeben"
    
    if reset:
        if nodeID in howfarDB:
            del howfarDB[nodeID]
    
    if nodeID not in howfarDB:
        #register first point NodeID, lat, lon, time, point
        howfarDB[nodeID] = [{'lat': lat, 'lon': lon, 'time': datetime.now()}]
        if reset:
            return "Streckenzähler zurückgesetzt, neuer Startpunkt🗺️"
        else:
            return "Startpunkt gespeichert🗺️"
    else:
        #de-dupe points if same as last point
        if howfarDB[nodeID][-1]['lat'] == lat and howfarDB[nodeID][-1]['lon'] == lon:
            dupe = True
            msg = "No New GPS📍 "
        # calculate distance from last point in howfarDB
        last_point = howfarDB[nodeID][-1]
        lat1 = math.radians(last_point['lat'])
        lon1 = math.radians(last_point['lon'])
        lat2 = math.radians(lat)
        lon2 = math.radians(lon)
        dlon = lon2 - lon1
        dlat = lat2 - lat1
        a = math.sin(dlat / 2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2)**2
        c = 2 * math.asin(math.sqrt(a))

        distance_km = c * r
        if my_settings.use_metric:
            msg += f"{distance_km:.2f} km"
        else:
            distance_miles = distance_km * 0.621371
            msg += f"{distance_miles:.2f} miles"
        
        #calculate bearing
        x = math.sin(dlon) * math.cos(lat2)
        y = math.cos(lat1) * math.sin(lat2) - (math.sin(lat1) * math.cos(lat2) * math.cos(dlon))
        initial_bearing = math.atan2(x, y)
        initial_bearing = math.degrees(initial_bearing)
        compass_bearing = (initial_bearing + 360) % 360
        msg += f" 🧭{compass_bearing:.2f}° Bearing from last📍"

        # calculate the speed if time difference is more than 1 minute
        time_diff = datetime.now() - last_point['time']
        if time_diff.total_seconds() > 60:
            hours = time_diff.total_seconds() / 3600
            if my_settings.use_metric:
                speed = distance_km / hours
                speed_str = f"{speed:.2f} km/h"
            else:
                speed_mph = (distance_km * 0.621371) / hours
                speed_str = f"{speed_mph:.2f} mph"
            msg += f", travel time: {int(time_diff.total_seconds()//60)} min, Speed: {speed_str}"

        # calculate total distance traveled including this point computed in distance_km from calculate distance from last point in howfarDB
        total_distance_km = 0.0
        for i in range(1, len(howfarDB[nodeID])):
            point1 = howfarDB[nodeID][i-1]
            point2 = howfarDB[nodeID][i]
            lat1 = math.radians(point1['lat'])
            lon1 = math.radians(point1['lon'])
            lat2 = math.radians(point2['lat'])
            lon2 = math.radians(point2['lon'])
            dlon = lon2 - lon1
            dlat = lat2 - lat1
            a = math.sin(dlat / 2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2)**2
            c = 2 * math.asin(math.sqrt(a))
            total_distance_km += c * r
        # add the distance from last point to current point
        total_distance_km += distance_km
        if my_settings.use_metric:
            msg += f", Total: {total_distance_km:.2f} km"
        else:
            total_distance_miles = total_distance_km * 0.621371
            msg += f", Total: {total_distance_miles:.2f} miles"
        
        # update the last point in howfarDB
        if not dupe:
            howfarDB[nodeID].append({'lat': lat, 'lon': lon, 'time': datetime.now()})
        
        # if points 3+ are within 30 meters of the first point add the area of the polygon
        if len(howfarDB[nodeID]) >= 3:
            points = []
            # loop the howfarDB to get all the points except the current nodeID
            for key in howfarDB:
                if key != nodeID:
                    points.append((howfarDB[key][-1]['lat'], howfarDB[key][-1]['lon']))
            # loop the howfarDB[nodeID] to get the points
            for point in howfarDB[nodeID]:
                points.append((point['lat'], point['lon']))
            # close the polygon by adding the first point to the end
            points.append((howfarDB[nodeID][0]['lat'], howfarDB[nodeID][0]['lon']))
            # calculate the area of the polygon
            area = 0.0
            for i in range(len(points)-1):
                lat1 = math.radians(points[i][0])
                lon1 = math.radians(points[i][1])
                lat2 = math.radians(points[i+1][0])
                lon2 = math.radians(points[i+1][1])
                area += (lon2 - lon1) * (2 + math.sin(lat1) + math.sin(lat2))
            area = area * (6378137 ** 2) / 2.0
            area = abs(area) / 1e6 # convert to square kilometers

            if my_settings.use_metric:
                msg += f", Area: {area:.2f} sq.km (approx)"
            else:
                area_miles = area * 0.386102
                msg += f", Area: {area_miles:.2f} sq.mi (approx)"
            
            #calculate the centroid of the polygon
            x = 0.0
            y = 0.0
            z = 0.0
            for point in points[:-1]:
                lat_rad = math.radians(point[0])
                lon_rad = math.radians(point[1])
                x += math.cos(lat_rad) * math.cos(lon_rad)
                y += math.cos(lat_rad) * math.sin(lon_rad)
                z += math.sin(lat_rad)
            total_points = len(points) - 1
            x /= total_points
            y /= total_points
            z /= total_points
            lon_centroid = math.atan2(y, x)
            hyp = math.sqrt(x * x + y * y)
            lat_centroid = math.atan2(z, hyp)
            lat_centroid = math.degrees(lat_centroid)
            lon_centroid = math.degrees(lon_centroid)
            msg += f", Centroid: {lat_centroid:.5f}, {lon_centroid:.5f}"

        return msg

# Highfly / OpenSky matching: horizontal + altitude (not altitude-only).
# ~0.2° box ≈ 22 km; reject beyond max_horizontal_km even if in the box.
_OPENSKY_BOX_DEG = 0.20
_OPENSKY_MAX_HORIZONTAL_KM = 20.0
_OPENSKY_ALTITUDE_WINDOW_M = 900.0
# Prefer same icao24 within this extra score budget (stability across alerts).
_OPENSKY_ICAO_PREF_SCORE = 5.0
# Score: km + (alt_diff_m / 100) so 100 m alt ≈ 1 km horizontal.
_OPENSKY_ALT_SCORE_PER_100M = 1.0


def _opensky_to_float(v):
    """Coerce OpenSky numeric fields; empty / N/A → None."""
    try:
        if v is None:
            return None
        if isinstance(v, (int, float)):
            return float(v)
        s = str(v).strip()
        if s == "" or s.upper() == "N/A":
            return None
        return float(s)
    except Exception:
        return None


def _opensky_haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p = math.pi / 180.0
    a = (
        0.5
        - math.cos((lat2 - lat1) * p) / 2
        + math.cos(lat1 * p) * math.cos(lat2 * p) * (1 - math.cos((lon2 - lon1) * p)) / 2
    )
    return 2 * r * math.asin(math.sqrt(max(0.0, min(1.0, a))))


def _normalize_opensky_state(aircraft) -> dict | None:
    """Parse one OpenSky state vector into a candidate dict, or None if unusable."""
    try:
        if not aircraft or len(aircraft) < 14:
            return None
        icao24 = (aircraft[0] or "").strip().lower() if aircraft[0] else ""
        callsign = aircraft[1].strip() if aircraft[1] else "N/A"
        origin_country = aircraft[2] if aircraft[2] is not None else "N/A"
        lon = _opensky_to_float(aircraft[5])
        lat = _opensky_to_float(aircraft[6])
        baro_altitude = _opensky_to_float(aircraft[7])
        on_ground = bool(aircraft[8]) if aircraft[8] is not None else False
        velocity = aircraft[9] if aircraft[9] is not None else "N/A"
        true_track = aircraft[10] if aircraft[10] is not None else "N/A"
        vertical_rate = aircraft[11] if aircraft[11] is not None else "N/A"
        sensors = aircraft[12] if aircraft[12] is not None else "N/A"
        geo_altitude = _opensky_to_float(aircraft[13])
        squawk = aircraft[14] if len(aircraft) > 14 and aircraft[14] is not None else "N/A"
    except Exception:
        return None
    if on_ground or lat is None or lon is None:
        return None
    plane_alt = geo_altitude if geo_altitude is not None else baro_altitude
    if plane_alt is None:
        return None
    return {
        "icao24": icao24 or "N/A",
        "callsign": callsign,
        "origin_country": origin_country,
        "latitude": lat,
        "longitude": lon,
        "velocity": velocity,
        "true_track": true_track,
        "vertical_rate": vertical_rate,
        "sensors": sensors,
        "altitude": baro_altitude,
        "geo_altitude": geo_altitude,
        "plane_altitude": plane_alt,
        "squawk": squawk,
    }


def select_nearest_opensky_aircraft(
    states,
    node_lat: float,
    node_lon: float,
    node_altitude: float,
    *,
    altitude_window: float = _OPENSKY_ALTITUDE_WINDOW_M,
    max_horizontal_km: float = _OPENSKY_MAX_HORIZONTAL_KM,
    prefer_icao24: str | None = None,
):
    """
    Pick the best OpenSky state near a high-flying node.

    Ranking uses horizontal distance (km) plus altitude delta (100 m ≈ 1 km).
    Candidates beyond max_horizontal_km or altitude_window are rejected.
    When prefer_icao24 is set and still in range, it wins within a small score budget.
    """
    if not states or node_altitude is None or float(node_altitude) == 0:
        return False
    prefer = (prefer_icao24 or "").strip().lower() or None
    best = None
    best_score = float("inf")
    preferred = None
    preferred_score = float("inf")

    for raw in states:
        cand = _normalize_opensky_state(raw)
        if cand is None:
            continue
        try:
            alt_diff = abs(float(cand["plane_altitude"]) - float(node_altitude))
        except Exception:
            continue
        if alt_diff > float(altitude_window):
            continue
        dist_km = _opensky_haversine_km(
            node_lat, node_lon, float(cand["latitude"]), float(cand["longitude"])
        )
        if dist_km > float(max_horizontal_km):
            continue
        score = dist_km + (alt_diff / 100.0) * _OPENSKY_ALT_SCORE_PER_100M
        out = dict(cand)
        out["distance_km"] = round(dist_km, 2)
        out["altitude_diff_m"] = round(alt_diff, 1)
        out["match_score"] = round(score, 3)
        if score < best_score:
            best_score = score
            best = out
        if prefer and cand.get("icao24") == prefer and score < preferred_score:
            preferred_score = score
            preferred = out

    if preferred is not None and best is not None:
        if preferred_score <= best_score + _OPENSKY_ICAO_PREF_SCORE:
            return preferred
        # Outside preference budget → stick with the better geometric match.
        return best
    return preferred if preferred is not None else (best if best is not None else False)


_ADSDB_CALLSIGN_URL = "https://api.adsbdb.com/v0/callsign/{callsign}"


def _normalize_flight_callsign(callsign) -> str | None:
    """Strip OpenSky padding; return None when missing/unknown."""
    if callsign is None:
        return None
    s = str(callsign).strip().upper()
    if not s or s == "N/A":
        return None
    return s


def _airport_code(airport: dict | None) -> str | None:
    """Prefer IATA (FRA) for mesh brevity; fall back to ICAO (EDDF)."""
    if not isinstance(airport, dict):
        return None
    for key in ("iata_code", "icao_code"):
        raw = airport.get(key)
        if raw is None:
            continue
        code = str(raw).strip().upper()
        if code:
            return code
    return None


def parse_adsbdb_flightroute(payload) -> dict | None:
    """
    Extract display-only From/To codes from an adsbdb callsign response.
    Does not persist — route data must only appear in the alert text (adsbdb ToS).
    """
    if not isinstance(payload, dict):
        return None
    response = payload.get("response")
    if not isinstance(response, dict):
        return None
    route = response.get("flightroute")
    if not isinstance(route, dict):
        return None
    from_code = _airport_code(route.get("origin"))
    to_code = _airport_code(route.get("destination"))
    if not from_code or not to_code:
        return None
    return {"from": from_code, "to": to_code}


def get_adsbdb_route(callsign) -> dict | None:
    """
    Typical route for a callsign via adsbdb (GET /v0/callsign/…).
    Returns {"from": "FRA", "to": "TXL"} or None. Display-only — never store in DB.
    """
    cs = _normalize_flight_callsign(callsign)
    if not cs:
        return None
    url = _ADSDB_CALLSIGN_URL.format(callsign=requests.utils.quote(cs, safe=""))
    try:
        resp = requests.get(url, timeout=my_settings.urlTimeoutSeconds)
    except requests.exceptions.RequestException as e:
        logger.debug(f"Location: adsbdb route lookup failed for {cs}: {e}")
        return None
    if resp.status_code == 404:
        return None
    if not resp.ok:
        logger.debug(f"Location: adsbdb HTTP {resp.status_code} for {cs}")
        return None
    try:
        return parse_adsbdb_flightroute(resp.json())
    except Exception as e:
        logger.debug(f"Location: adsbdb parse error for {cs}: {e}")
        return None


def enrich_highfly_flight_info(flight_info: dict) -> dict:
    """
    After OpenSky match, optionally attach adsbdb From/To for the alert only.
    Mutates a shallow copy; never writes route data to disk/DB.
    """
    if not isinstance(flight_info, dict):
        return flight_info
    out = dict(flight_info)
    if out.get("route_from") and out.get("route_to"):
        return out
    route = get_adsbdb_route(out.get("callsign"))
    if route:
        out["route_from"] = route["from"]
        out["route_to"] = route["to"]
    return out


def format_highfly_alert(
    short_name: str,
    hex_id: str,
    altitude_m: float,
    flight_info: dict | None = None,
) -> str:
    """
    Mesh-friendly highfly alert. Velocity in km/h; Land = registration country;
    From/To when adsbdb provided airport codes (display-only).
    """
    try:
        alt_m = float(altitude_m)
    except (TypeError, ValueError):
        alt_m = 0.0
    alt_ft = round(alt_m * 3.28084)
    short = (short_name or "").strip()
    hex_s = (hex_id or "").strip()
    if short and hex_s and short != hex_s and not short.startswith("!"):
        node_label = f"{short} {hex_s}"
    else:
        node_label = hex_s or short or "?"
    lines = [
        "🚀 High Altitude Detected!",
        f"{node_label} Alt:{alt_ft:,.0f}ft/{alt_m:,.0f}m",
    ]
    if not flight_info or not isinstance(flight_info, dict):
        return "\n".join(lines)

    callsign = (str(flight_info.get("callsign") or "N/A")).strip() or "N/A"
    plane_alt = flight_info.get("geo_altitude")
    if plane_alt is None:
        plane_alt = flight_info.get("altitude")
    try:
        plane_alt_s = f"{int(float(plane_alt))}m" if plane_alt is not None else "N/A"
    except (TypeError, ValueError):
        plane_alt_s = "N/A"

    vel_kmh_s = "N/A"
    vel_raw = flight_info.get("velocity")
    try:
        if vel_raw is not None and str(vel_raw).strip().upper() != "N/A":
            vel_kmh_s = f"{int(round(float(vel_raw) * 3.6))}km/h"
    except (TypeError, ValueError):
        pass

    heading_s = "N/A"
    track = flight_info.get("true_track")
    try:
        if track is not None and str(track).strip().upper() != "N/A":
            heading_s = f"{int(float(track))}°"
    except (TypeError, ValueError):
        pass

    lines.append("✈️Detected near:")
    lines.append(f"{callsign} Alt:{plane_alt_s} Vel:{vel_kmh_s} Heading:{heading_s}")

    origin = flight_info.get("origin_country")
    if origin is not None:
        origin_s = str(origin).strip()
        if origin_s and origin_s.upper() != "N/A":
            # OpenSky origin_country = registration / country of the aircraft.
            lines.append(f"Land:{origin_s}")

    route_from = str(flight_info.get("route_from") or "").strip().upper()
    route_to = str(flight_info.get("route_to") or "").strip().upper()
    if route_from and route_to:
        lines.append(f"From:{route_from} To:{route_to}")
    return "\n".join(lines)


def get_openskynetwork(
    lat=0,
    lon=0,
    node_altitude=0,
    altitude_window=_OPENSKY_ALTITUDE_WINDOW_M,
    prefer_icao24: str | None = None,
    max_horizontal_km: float = _OPENSKY_MAX_HORIZONTAL_KM,
):
    """
    Returns the nearest suitable aircraft from OpenSky Network near lat/lon/node_altitude,
    or False if none match. Matching uses horizontal distance + altitude (and optional
    icao24 preference), not altitude-only.
    """
    try:
        try:
            lat = float(lat)
            lon = float(lon)
        except Exception:
            return False

        node_altitude = _opensky_to_float(node_altitude) or 0.0
        if lat == 0 and lon == 0:
            return False
        if node_altitude == 0:
            return False

        box_size = _OPENSKY_BOX_DEG
        lamin = lat - box_size
        lamax = lat + box_size
        lomin = lon - box_size
        lomax = lon + box_size

        opensky_url = (
            f"https://opensky-network.org/api/states/all?lamin={lamin}&lomin={lomin}"
            f"&lamax={lamax}&lomax={lomax}"
        )
        try:
            aircraft_data = requests.get(opensky_url, timeout=my_settings.urlTimeoutSeconds)
            if not aircraft_data.ok:
                logger.warning("Location:Error fetching aircraft data from OpenSky Network")
                return False
        except requests.exceptions.RequestException:
            logger.warning("Location:Error fetching aircraft data from OpenSky Network")
            return False

        aircraft_json = aircraft_data.json()
        if "states" not in aircraft_json or not aircraft_json["states"]:
            return False

        aircraft_list = aircraft_json["states"]
        logger.debug(
            f"Location: OpenSky Network: Found {len(aircraft_list)} possible aircraft in area"
        )
        return select_nearest_opensky_aircraft(
            aircraft_list,
            lat,
            lon,
            node_altitude,
            altitude_window=altitude_window,
            max_horizontal_km=max_horizontal_km,
            prefer_icao24=prefer_icao24,
        )
    except Exception as e:
        logger.debug(f"SYSTEM: Location HighFly: Error processing OpenSky Network data: {e}")
        return False

def get_public_location_admin_manage():
    """Get the public_location_admin_manage setting directly from config file
    This ensures the setting is reloaded fresh on first load of the program
    """
    import configparser
    config = configparser.ConfigParser()
    try:
        config.read("config.ini", encoding='utf-8')
        return config['location'].getboolean('public_location_admin_manage', False)
    except Exception:
        return False

def get_delete_public_locations_admins_only():
    """Get the delete_public_locations_admins_only setting directly from config file
    This ensures the setting is reloaded fresh on first load of the program
    """
    import configparser
    config = configparser.ConfigParser()
    try:
        config.read("config.ini", encoding='utf-8')
        return config['location'].getboolean('delete_public_locations_admins_only', False)
    except Exception:
        return False

def get_node_altitude(nodeID, deviceID=1):
    """Höhe in Metern (NodeDB, positionMetadata, Mesh-Karte) oder None."""
    try:
        from modules.system import get_node_altitude_m

        return get_node_altitude_m(nodeID, deviceID)
    except Exception as e:
        logger.debug(f"Location: Error getting altitude for node {nodeID}: {e}")
        return None

def initialize_locations_database():
    """Initialize the SQLite database for storing saved locations"""
    try:
        # Ensure data directory exists
        db_dir = os.path.dirname(my_settings.locations_db)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        
        conn = sqlite3.connect(my_settings.locations_db)
        c = conn.cursor()
        logger.debug("Location: Initializing locations database...")
        
        # Check if table exists and get its structure
        c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='locations'")
        table_exists = c.fetchone() is not None
        
        if table_exists:
            # Check if is_public column exists
            c.execute("PRAGMA table_info(locations)")
            columns_info = c.fetchall()
            column_names = [col[1] for col in columns_info]
            
            # Check for UNIQUE constraint on location_name by examining the table schema
            c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='locations'")
            table_sql = c.fetchone()
            has_unique_constraint = False
            if table_sql and table_sql[0]:
                # Check if UNIQUE constraint exists in the table definition
                if 'UNIQUE' in table_sql[0].upper() and 'location_name' in table_sql[0]:
                    has_unique_constraint = True
            
            # If UNIQUE constraint exists, we need to recreate the table
            if has_unique_constraint:
                logger.debug("Location: Removing UNIQUE constraint from locations table")
                # Create temporary table without UNIQUE constraint
                c.execute('''CREATE TABLE locations_new
                             (location_id INTEGER PRIMARY KEY AUTOINCREMENT,
                              location_name TEXT NOT NULL,
                              latitude REAL NOT NULL,
                              longitude REAL NOT NULL,
                              altitude REAL,
                              description TEXT,
                              userID TEXT,
                              is_public INTEGER DEFAULT 0,
                              created_date TEXT,
                              created_time TEXT)''')
                
                # Copy data from old table to new table
                c.execute('''INSERT INTO locations_new 
                            (location_id, location_name, latitude, longitude, description, userID, 
                             is_public, created_date, created_time)
                            SELECT location_id, location_name, latitude, longitude, description, userID,
                                   COALESCE(is_public, 0), created_date, created_time
                            FROM locations''')
                
                # Drop old table
                c.execute("DROP TABLE locations")
                
                # Rename new table
                c.execute("ALTER TABLE locations_new RENAME TO locations")
                
                logger.debug("Location: Successfully removed UNIQUE constraint")
                
                # Refresh column list after table recreation
                c.execute("PRAGMA table_info(locations)")
                columns_info = c.fetchall()
                column_names = [col[1] for col in columns_info]
            
            # Add is_public column if it doesn't exist (migration)
            if 'is_public' not in column_names:
                try:
                    c.execute('''ALTER TABLE locations ADD COLUMN is_public INTEGER DEFAULT 0''')
                    logger.debug("Location: Added is_public column to locations table")
                except sqlite3.OperationalError:
                    # Column might already exist, ignore
                    pass
            
            # Add altitude column if it doesn't exist (migration)
            if 'altitude' not in column_names:
                try:
                    c.execute('''ALTER TABLE locations ADD COLUMN altitude REAL''')
                    logger.debug("Location: Added altitude column to locations table")
                except sqlite3.OperationalError:
                    # Column might already exist, ignore
                    pass
        else:
            # Table doesn't exist, create it without UNIQUE constraint
            c.execute('''CREATE TABLE locations
                         (location_id INTEGER PRIMARY KEY AUTOINCREMENT,
                          location_name TEXT NOT NULL,
                          latitude REAL NOT NULL,
                          longitude REAL NOT NULL,
                          altitude REAL,
                          description TEXT,
                          userID TEXT,
                          is_public INTEGER DEFAULT 0,
                          created_date TEXT,
                          created_time TEXT)''')
        
        # Create index for faster lookups (non-unique)
        c.execute('''CREATE INDEX IF NOT EXISTS idx_location_name_user 
                     ON locations(location_name, userID, is_public)''')
        
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        logger.warning(f"Location: Failed to initialize locations database: {e}")
        return False

def save_location_to_db(location_name, lat, lon, description="", userID="", is_public=False, altitude=None):
    """Save a location to the SQLite database
    
    Returns:
        (success, message, conflict_info)
        conflict_info is None if no conflict, or dict with conflict details if conflict exists
    """
    try:
        if not location_name or not location_name.strip():
            return False, "Location name cannot be empty", None
        
        # Check if public locations are admin-only and user is not admin
        if is_public and get_public_location_admin_manage():
            from modules.system import is_authenticated_admin
            if not is_authenticated_admin(userID):
                return False, "Only admins can save public locations.", None
        
        conn = sqlite3.connect(my_settings.locations_db)
        c = conn.cursor()
        
        location_name_clean = location_name.strip()
        
        # Check for conflicts
        # 1. Check if user already has a location with this name (private or public)
        c.execute('''SELECT location_id, is_public FROM locations 
                     WHERE location_name = ? AND userID = ?''', 
                  (location_name_clean, userID))
        user_existing = c.fetchone()
        
        if user_existing:
            conn.close()
            return False, f"Location '{location_name}' already exists for your node", None
        
        # 2. Check if there's a public location with this name
        # Note: We allow public locations to overlap with other users' private locations
        # Only check for existing public locations to prevent duplicate public locations
        c.execute('''SELECT location_id, userID, description FROM locations 
                     WHERE location_name = ? AND is_public = 1''', 
                  (location_name_clean,))
        public_existing = c.fetchone()
        
        if public_existing:
            if not is_public:
                # User is trying to create private location but public one exists
                # They can use "map public <name>" to access the public location
                conn.close()
                return False, f"Public location '{location_name}' already exists. Use 'map public {location_name}' to access it.", None
            else:
                # User is trying to create public location but one already exists
                # Only one public location per name globally
                conn.close()
                return False, f"Public location '{location_name}' already exists", None
        
        # 3. If saving as public, we don't check for other users' private locations
        # This allows public locations to overlap with private location names
        
        # Insert new location
        now = datetime.now()
        c.execute('''INSERT INTO locations 
                     (location_name, latitude, longitude, altitude, description, userID, is_public, created_date, created_time)
                     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                  (location_name_clean, lat, lon, altitude, description, userID, 1 if is_public else 0,
                   now.strftime("%Y-%m-%d"), now.strftime("%H:%M:%S")))
        conn.commit()
        conn.close()
        
        visibility = "public" if is_public else "private"
        logger.debug(f"Location: Saved {visibility} location '{location_name}' to database")
        return True, f"Location '{location_name}' saved as {visibility}", None
    except Exception as e:
        logger.error(f"Location: Failed to save location: {e}")
        return False, f"Error saving location: {e}", None

def get_location_from_db(location_name, userID=None):
    """Retrieve a location from the database by name
    
    Returns:
        - User's private location if exists
        - Public location if exists
        - None if not found
    """
    try:
        conn = sqlite3.connect(my_settings.locations_db)
        c = conn.cursor()
        location_name_clean = location_name.strip()
        
        # First, try to get user's private location
        if userID:
            c.execute('''SELECT location_name, latitude, longitude, altitude, description, userID, is_public, created_date, created_time
                         FROM locations 
                         WHERE location_name = ? AND userID = ? AND is_public = 0''', 
                      (location_name_clean, userID))
            result = c.fetchone()
            if result:
                conn.close()
                return {
                    'name': result[0],
                    'lat': result[1],
                    'lon': result[2],
                    'altitude': result[3],
                    'description': result[4],
                    'userID': result[5],
                    'is_public': bool(result[6]),
                    'created_date': result[7],
                    'created_time': result[8]
                }
        
        # Then try public location
        c.execute('''SELECT location_name, latitude, longitude, altitude, description, userID, is_public, created_date, created_time
                     FROM locations 
                     WHERE location_name = ? AND is_public = 1''', 
                  (location_name_clean,))
        result = c.fetchone()
        conn.close()
        
        if result:
            return {
                'name': result[0],
                'lat': result[1],
                'lon': result[2],
                'altitude': result[3],
                'description': result[4],
                'userID': result[5],
                'is_public': bool(result[6]),
                'created_date': result[7],
                'created_time': result[8]
            }
        return None
    except Exception as e:
        logger.error(f"Location: Failed to retrieve location: {e}")
        return None

def get_public_location_from_db(location_name):
    """Retrieve only a public location from the database by name (ignores private locations)
    
    Returns:
        - Public location if exists
        - None if not found
    """
    try:
        conn = sqlite3.connect(my_settings.locations_db)
        c = conn.cursor()
        location_name_clean = location_name.strip()
        
        # Get only public location
        c.execute('''SELECT location_name, latitude, longitude, altitude, description, userID, is_public, created_date, created_time
                     FROM locations 
                     WHERE location_name = ? AND is_public = 1''', 
                  (location_name_clean,))
        result = c.fetchone()
        conn.close()
        
        if result:
            return {
                'name': result[0],
                'lat': result[1],
                'lon': result[2],
                'altitude': result[3],
                'description': result[4],
                'userID': result[5],
                'is_public': bool(result[6]),
                'created_date': result[7],
                'created_time': result[8]
            }
        return None
    except Exception as e:
        logger.error(f"Location: Failed to retrieve public location: {e}")
        return None

MAP_LIST_PAGE_SIZE = 10


def parse_map_list_page(command):
    """„list“ oder „list 2“ → Seitenzahl; sonst None (kein list-Befehl)."""
    words = str(command or "").strip().lower().split()
    if not words or words[0] != "list" or len(words) > 2:
        return None
    if len(words) == 2:
        if not words[1].isdigit():
            return None
        return max(1, int(words[1]))
    return 1


def list_locations_from_db(userID=None, page=1):
    """List saved locations
    
    Shows:
        - User's private locations
        - All public locations

    Seitenweise (10 je Seite), damit eine Anfrage nicht beliebig viele Pakete auslöst.
    """
    try:
        conn = sqlite3.connect(my_settings.locations_db)
        c = conn.cursor()
        
        if userID:
            # Get user's private locations and all public locations
            c.execute('''SELECT location_name, latitude, longitude, altitude, description, is_public, created_date
                         FROM locations 
                         WHERE (userID = ? AND is_public = 0) OR is_public = 1
                         ORDER BY is_public ASC, location_name''', (userID,))
        else:
            # Get all public locations only
            c.execute('''SELECT location_name, latitude, longitude, altitude, description, is_public, created_date
                         FROM locations 
                         WHERE is_public = 1
                         ORDER BY location_name''')
        
        results = c.fetchall()  # Get ALL results, no limit
        conn.close()
        
        if not results:
            return "Keine gespeicherten Orte"
        
        locations_list = f"Saved Locations ({len(results)} total):\n"
        pages = max(1, -(-len(results) // MAP_LIST_PAGE_SIZE))
        page = min(max(1, int(page or 1)), pages)
        start = (page - 1) * MAP_LIST_PAGE_SIZE
        for result in results[start:start + MAP_LIST_PAGE_SIZE]:
            is_public = bool(result[5])
            visibility = "🌐Public" if is_public else "🔒Private"
            locations_list += f"  • {result[0]} ({result[1]:.5f}, {result[2]:.5f})"
            if result[3] is not None:  # altitude
                locations_list += f" @ {result[3]:.1f}m"
            locations_list += f" [{visibility}]"
            if result[4]:  # description
                locations_list += f" - {result[4]}"
            locations_list += "\n"
        if pages > 1:
            locations_list += f"Seite {page}/{pages}"
            if page < pages:
                locations_list += f" · weiter: map list {page + 1}"
        return locations_list.strip()
    except Exception as e:
        logger.error(f"Location: Failed to list locations: {e}")
        return f"Error listing locations: {e}"

def delete_location_from_db(location_name, userID=""):
    """Delete a location from the database
    
    Returns:
        (success, message)
    """
    try:
        if not location_name or not location_name.strip():
            return False, "Location name cannot be empty"
        
        conn = sqlite3.connect(my_settings.locations_db)
        c = conn.cursor()
        location_name_clean = location_name.strip()
        
        # Check if location exists - prioritize user's private location, then public
        # First try to get user's private location
        c.execute('''SELECT location_id, userID, is_public FROM locations 
                     WHERE location_name = ? AND userID = ? AND is_public = 0''', 
                  (location_name_clean, userID))
        location = c.fetchone()
        
        # If not found, try public location
        if not location:
            c.execute('''SELECT location_id, userID, is_public FROM locations 
                         WHERE location_name = ? AND is_public = 1''', 
                      (location_name_clean,))
            location = c.fetchone()
        
        # If still not found, try any location (for admin delete)
        if not location:
            c.execute('''SELECT location_id, userID, is_public FROM locations 
                         WHERE location_name = ? LIMIT 1''', 
                      (location_name_clean,))
            location = c.fetchone()
        
        if not location:
            conn.close()
            return False, f"Location '{location_name}' not found"
        
        location_id, location_userID, is_public = location
        
        # Check permissions
        # Users can only delete their own private locations
        # Admins can delete any location if delete_public_locations_admins_only is enabled
        is_admin = False
        if get_delete_public_locations_admins_only():
            from modules.system import is_authenticated_admin
            is_admin = is_authenticated_admin(userID)
        
        # Check if user owns this location
        is_owner = (str(location_userID) == str(userID))
        
        # Determine if deletion is allowed
        can_delete = False
        if is_public:
            # Public locations: only admins can delete if admin-only is enabled
            if get_delete_public_locations_admins_only():
                can_delete = is_admin
            else:
                # If not admin-only, then anyone can delete public locations
                can_delete = True
        else:
            # Private locations: owner can always delete
            can_delete = is_owner
        
        if not can_delete:
            conn.close()
            if is_public and get_delete_public_locations_admins_only():
                return False, "Only admins can delete public locations."
            else:
                return False, f"You can only delete your own locations. This location belongs to another user."
        
        # Delete the location
        c.execute('''DELETE FROM locations WHERE location_id = ?''', (location_id,))
        conn.commit()
        conn.close()
        
        visibility = "public" if is_public else "private"
        logger.debug(f"Location: Deleted {visibility} location '{location_name}' from database")
        return True, f"Location '{location_name}' deleted"
    except Exception as e:
        logger.error(f"Location: Failed to delete location: {e}")
        return False, f"Error deleting location: {e}"

def calculate_heading_and_distance(lat1, lon1, lat2, lon2):
    """Calculate heading (bearing) and distance between two points"""
    if lat1 == 0 and lon1 == 0:
        return None, None, "Current location not available"
    if lat2 == 0 and lon2 == 0:
        return None, None, "Target location not available"
    
    # Calculate distance using Haversine formula
    r = 6371  # Earth radius in kilometers
    lat1_rad = math.radians(lat1)
    lon1_rad = math.radians(lon1)
    lat2_rad = math.radians(lat2)
    lon2_rad = math.radians(lon2)
    
    dlon = lon2_rad - lon1_rad
    dlat = lat2_rad - lat1_rad
    
    a = math.sin(dlat / 2)**2 + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(dlon / 2)**2
    c = 2 * math.asin(math.sqrt(a))
    distance_km = c * r
    
    # Calculate bearing
    x = math.sin(dlon) * math.cos(lat2_rad)
    y = math.cos(lat1_rad) * math.sin(lat2_rad) - (math.sin(lat1_rad) * math.cos(lat2_rad) * math.cos(dlon))
    initial_bearing = math.atan2(x, y)
    initial_bearing = math.degrees(initial_bearing)
    compass_bearing = (initial_bearing + 360) % 360
    
    return compass_bearing, distance_km, None

def log_locationData_toMap(userID, location, message):
    """
    Logs location data to a CSV file for meshing purposes.
    Returns True if successful, False otherwise.
    """
    lat, lon = location
    if lat is None or lon is None or lat == 0.0 or lon == 0.0:
        return False

    # Set default directory to ../data/
    default_dir = os.path.join(os.path.dirname(__file__), "..", "data")
    os.makedirs(default_dir, exist_ok=True)
    map_filepath = os.path.join(default_dir, "map_data.csv")

    # Check if the file exists to determine if we need to write headers
    write_header = not os.path.isfile(map_filepath) or os.path.getsize(map_filepath) == 0

    try:
        with open(map_filepath, mode='a', newline='') as csvfile:
            fieldnames = ['userID', 'Latitude', 'Longitude', 'Description']
            writer = csv.DictWriter(csvfile, fieldnames=fieldnames)

            # Write headers only if the file did not exist before or is empty
            if write_header:
                writer.writeheader()

            writer.writerow({
                'userID': userID,
                'Latitude': lat,
                'Longitude': lon,
                'Description': message if message else ""
            })

        logger.debug(f"Logged location for {userID} to {map_filepath}")
        return True
    except Exception as e:
        logger.error(f"Failed to log location for {userID}: {e}")
        return False

def mapHandler(userID, deviceID, channel_number, message, snr, rssi, hop):
    from modules.location_request import resolve_or_request_location
    from modules.system import get_node_location
    map_idx = message.lower().index("map")
    command = message[map_idx + len("map"):].strip()
    command = str(command)

    if command.strip().lower() == "help":
        return (
            f"'map save <name> [description]' - Save private\n"
            f"'map save public <name> [desc]' - Save public\n"
            f"'map <name>' - heading to saved\n"
            f"'map public <name>' - heading to public\n"
            f"'map delete <name>' \n"
            f"'map list' - List\n"
            f"'map log <description>' - Log CSV\n"
        )

    cmd_l = command.lower().strip()
    needs_gps = not (parse_map_list_page(cmd_l) is not None or cmd_l.startswith("delete "))

    def _run_with_loc(lat, lon, location):
        return _map_handler_body(
            userID, deviceID, channel_number, command, snr, rssi, hop, lat, lon, location
        )

    if needs_gps:
        def build(lat, lon, source, label):
            location = [lat, lon]
            return _run_with_loc(lat, lon, location)

        resolved = resolve_or_request_location(
            message,
            userID,
            deviceID,
            command_tokens=("map",),
            cmd_key="map",
            timeout_kind="gps_only",
            build_response=build,
        )
        if resolved is None:
            return ""
        if isinstance(resolved, str):
            return resolved
        lat, lon, source, label = resolved
        return build(lat, lon, source, label)

    location = get_node_location(userID, deviceID)
    lat = location[0] if location else None
    lon = location[1] if location else None
    return _run_with_loc(lat, lon, location)


def _map_handler_body(userID, deviceID, channel_number, command, snr, rssi, hop, lat, lon, location):
    # Handle "save" command
    if command.lower().startswith("save "):
        save_cmd = command[5:].strip()
        is_public = False
        
        # Check for "public" keyword
        if save_cmd.lower().startswith("public "):
            is_public = True
            save_cmd = save_cmd[7:].strip()  # Remove "public " prefix
        
        parts = save_cmd.split(" ", 1)
        if len(parts) < 1 or not parts[0]:
            if is_public:
                return "🚫 Nutzung: map save public <Name> [Beschreibung]"
            else:
                return "🚫 Nutzung: map save <Name> [Beschreibung]"
        
        location_name = parts[0]
        description = parts[1] if len(parts) > 1 else ""
        
        # Add SNR/RSSI info to description if available
        if snr is not None and rssi is not None:
            if description:
                description += f" SNR:{snr}dB RSSI:{rssi}dBm"
            else:
                description = f"SNR:{snr}dB RSSI:{rssi}dBm"
        
        if hop is not None:
            if description:
                description += f" Meta:{hop}"
            else:
                description = f"Meta:{hop}"
        
        if not location or len(location) != 2 or lat in (None, 0) or lon in (None, 0):
            return "🚫 Standortdaten fehlen oder ungültig."
        
        # Get altitude for the node
        altitude = get_node_altitude(userID, deviceID)
        
        success, msg, _ = save_location_to_db(location_name, lat, lon, description, str(userID), is_public, altitude)
        
        if success:
            return f"📍{msg}"
        else:
            return f"🚫{msg}"
    
    # Handle "list" command
    list_page = parse_map_list_page(command)
    if list_page is not None:
        return list_locations_from_db(str(userID), page=list_page)
    
    # Handle "delete" command
    if command.lower().startswith("delete "):
        location_name = command[7:].strip()  # Remove "delete " prefix
        if not location_name:
            return "🚫 Nutzung: map delete <Name>"
        
        success, msg = delete_location_from_db(location_name, str(userID))
        if success:
            return f"🗑️{msg}"
        else:
            return f"🚫{msg}"
    
    # Handle "public" command to retrieve public locations (even if user has private with same name)
    if command.lower().startswith("public "):
        location_name = command[7:].strip()  # Remove "public " prefix
        if not location_name:
            return "🚫 Nutzung: map public <Name>"
        
        saved_location = get_public_location_from_db(location_name)
        
        if saved_location:
            # Calculate heading and distance from current location
            if not location or len(location) != 2 or lat in (None, 0) or lon in (None, 0):
                result = f"📍{saved_location['name']} (Public): {saved_location['lat']:.5f}, {saved_location['lon']:.5f}"
                if saved_location.get('altitude') is not None:
                    result += f" @ {saved_location['altitude']:.1f}m"
                result += "\n🚫Current location not available for heading"
                return result
            
            bearing, distance_km, error = calculate_heading_and_distance(
                lat, lon, saved_location['lat'], saved_location['lon']
            )
            
            if error:
                return f"📍{saved_location['name']} (Public): {error}"
            
            # Format distance
            if my_settings.use_metric:
                distance_str = f"{distance_km:.2f} km"
            else:
                distance_miles = distance_km * 0.621371
                if distance_miles < 0.25:
                    # Convert to feet for short distances
                    distance_feet = distance_miles * 5280
                    distance_str = f"{distance_feet:.0f} ft"
                else:
                    distance_str = f"{distance_miles:.2f} miles"
            
            # Format bearing with cardinal direction
            bearing_rounded = round(bearing)
            cardinal = ""
            if bearing_rounded == 0 or bearing_rounded == 360:
                cardinal = "N"
            elif bearing_rounded == 90:
                cardinal = "E"
            elif bearing_rounded == 180:
                cardinal = "S"
            elif bearing_rounded == 270:
                cardinal = "W"
            elif 0 < bearing_rounded < 90:
                cardinal = "NE"
            elif 90 < bearing_rounded < 180:
                cardinal = "SE"
            elif 180 < bearing_rounded < 270:
                cardinal = "SW"
            elif 270 < bearing_rounded < 360:
                cardinal = "NW"
            
            result = f"📍{saved_location['name']} (Public)\n"
            result += f"🧭Heading: {bearing_rounded}° {cardinal}\n"
            result += f"📏Distance: {distance_str}"
            
            # Calculate altitude difference if both are available
            current_altitude = get_node_altitude(userID, deviceID)
            saved_altitude = saved_location.get('altitude')
            if current_altitude is not None and saved_altitude is not None:
                altitude_diff_m = saved_altitude - current_altitude # message altitude - DB altitude
                altitude_diff_ft = altitude_diff_m * 3.28084  # Convert meters to feet
                altitude_diff_ft_rounded = round(altitude_diff_ft)  # Round to nearest foot
                if altitude_diff_ft_rounded > 0:
                    result += f"\n⛰️Altitude: +{altitude_diff_ft_rounded}ft"  # Message is higher
                elif altitude_diff_ft_rounded < 0:
                    result += f"\n⛰️Altitude: {altitude_diff_ft_rounded}ft"  # Message is lower (negative already has -)
                else:
                    result += f"\n⛰️Altitude: ±0ft"
            
            if saved_location['description']:
                result += f"\n📝{saved_location['description']}"
            return result
        else:
            return f"🚫Public location '{location_name}' not found."
    
    # Handle "log" command for CSV logging
    if command.lower().startswith("log "):
        description = command[4:].strip()  # Remove "log " prefix
        # if no description provided, set to default
        if not description:
            description = "Logged:"
        # Sanitize description for CSV injection
        if description and description[0] in ('=', '+', '-', '@'):
            description = "'" + description

        # if there is SNR and RSSI info, append to description
        if snr is not None and rssi is not None:
            description += f" SNR:{snr}dB RSSI:{rssi}dBm"
        
        # if there is hop info, append to description
        if hop is not None:
            description += f" Meta:{hop}"

        # location should be a tuple: (lat, lon)
        if not location or len(location) != 2 or lat is None or lon is None:
            return "🚫 Standortdaten fehlen oder ungültig."

        success = log_locationData_toMap(userID, location, description)
        if success:
            return f"📍Location logged (CSV)"
        else:
            return "🚫 Ort konnte nicht gespeichert werden. Bitte erneut versuchen."
    
    # Handle location name lookup (get heading)
    if command.strip():
        location_name = command.strip()
        saved_location = get_location_from_db(location_name, str(userID))
        
        if saved_location:
            # Calculate heading and distance from current location
            if not location or len(location) != 2 or lat in (None, 0) or lon in (None, 0):
                result = f"📍{saved_location['name']}: {saved_location['lat']:.5f}, {saved_location['lon']:.5f}"
                if saved_location.get('altitude') is not None:
                    result += f" @ {saved_location['altitude']:.1f}m"
                result += "\n🚫Current location not available for heading"
                return result
            
            bearing, distance_km, error = calculate_heading_and_distance(
                lat, lon, saved_location['lat'], saved_location['lon']
            )
            
            if error:
                return f"📍{saved_location['name']}: {error}"
            
            # Format distance
            if my_settings.use_metric:
                distance_str = f"{distance_km:.2f} km"
            else:
                distance_miles = distance_km * 0.621371
                if distance_miles < 0.25:
                    # Convert to feet for short distances
                    distance_feet = distance_miles * 5280
                    distance_str = f"{distance_feet:.0f} ft"
                else:
                    distance_str = f"{distance_miles:.2f} miles"
            
            # Format bearing with cardinal direction
            bearing_rounded = round(bearing)
            cardinal = ""
            if bearing_rounded == 0 or bearing_rounded == 360:
                cardinal = "N"
            elif bearing_rounded == 90:
                cardinal = "E"
            elif bearing_rounded == 180:
                cardinal = "S"
            elif bearing_rounded == 270:
                cardinal = "W"
            elif 0 < bearing_rounded < 90:
                cardinal = "NE"
            elif 90 < bearing_rounded < 180:
                cardinal = "SE"
            elif 180 < bearing_rounded < 270:
                cardinal = "SW"
            elif 270 < bearing_rounded < 360:
                cardinal = "NW"
            
            result = f"📍{saved_location['name']}\n"
            result += f"🧭Heading: {bearing_rounded}° {cardinal}\n"
            result += f"📏Distance: {distance_str}"
            
            # Calculate altitude difference if both are available
            current_altitude = get_node_altitude(userID, deviceID)
            saved_altitude = saved_location.get('altitude')
            if current_altitude is not None and saved_altitude is not None:
                altitude_diff_m = saved_altitude - current_altitude # message altitude - DB altitude
                altitude_diff_ft = altitude_diff_m * 3.28084  # Convert meters to feet
                altitude_diff_ft_rounded = round(altitude_diff_ft)  # Round to nearest foot
                if altitude_diff_ft_rounded > 0:
                    result += f"\n⛰️Altitude: +{altitude_diff_ft_rounded}ft"  # Message is higher
                elif altitude_diff_ft_rounded < 0:
                    result += f"\n⛰️Altitude: {altitude_diff_ft_rounded}ft"  # Message is lower (negative already has -)
                else:
                    result += f"\n⛰️Altitude: ±0ft"
            
            if saved_location['description']:
                result += f"\n📝{saved_location['description']}"
            return result
        else:
            # Location not found
            return f"🚫Location '{location_name}' not found. Use 'map list' to see available locations."
    
    # Empty command - show help
    return "🗺️ Hilfe: map help"

# Initialize the locations database when module is imported
initialize_locations_database()
