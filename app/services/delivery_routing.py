import json
import math
import urllib.error
import urllib.parse
import urllib.request


NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OSRM_ROUTE_URL = "https://router.project-osrm.org/route/v1/driving"
OSRM_FALLBACK_ROUTE_URL = (
    "https://routing.openstreetmap.de/routed-car/route/v1/driving"
)
MAPBOX_ROUTE_URL = "https://api.mapbox.com/directions/v5/mapbox/driving"
REQUEST_TIMEOUT = 12
ROUTE_REQUEST_TIMEOUT = 8


class DeliveryRoutingError(RuntimeError):
    pass


def haversine_distance(origin, destination):
    lat1, lon1 = origin
    lat2, lon2 = destination
    radius = 6371.0
    latitude_delta = math.radians(lat2 - lat1)
    longitude_delta = math.radians(lon2 - lon1)
    a = (
        math.sin(latitude_delta / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(longitude_delta / 2) ** 2
    )
    return radius * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def optimize_stops(origin, stops):
    remaining = list(stops)
    ordered = []
    current = origin
    while remaining:
        nearest = min(
            remaining,
            key=lambda stop: haversine_distance(
                current,
                (stop["latitude"], stop["longitude"]),
            ),
        )
        ordered.append(nearest)
        remaining.remove(nearest)
        current = (nearest["latitude"], nearest["longitude"])
    improved = True
    while improved and len(ordered) > 2:
        improved = False
        for left in range(len(ordered) - 1):
            for right in range(left + 1, len(ordered)):
                before = (
                    origin
                    if left == 0
                    else (
                        ordered[left - 1]["latitude"],
                        ordered[left - 1]["longitude"],
                    )
                )
                after = (
                    (
                        ordered[right + 1]["latitude"],
                        ordered[right + 1]["longitude"],
                    )
                    if right + 1 < len(ordered)
                    else None
                )
                current_distance = haversine_distance(
                    before,
                    (ordered[left]["latitude"], ordered[left]["longitude"]),
                )
                if after:
                    current_distance += haversine_distance(
                        (ordered[right]["latitude"], ordered[right]["longitude"]),
                        after,
                    )
                reversed_distance = haversine_distance(
                    before,
                    (ordered[right]["latitude"], ordered[right]["longitude"]),
                )
                if after:
                    reversed_distance += haversine_distance(
                        (ordered[left]["latitude"], ordered[left]["longitude"]),
                        after,
                    )
                if reversed_distance + 0.001 < current_distance:
                    ordered[left : right + 1] = reversed(ordered[left : right + 1])
                    improved = True
                    break
            if improved:
                break
    return ordered


def _request_json(url, params, timeout=REQUEST_TIMEOUT):
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        f"{url}?{query}",
        headers={
            "User-Agent": "BuildCompare-Delivery/1.0",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
            return json.loads(payload)
    except urllib.error.HTTPError as exc:
        raise DeliveryRoutingError(
            f"Routing service returned HTTP {exc.code}."
        ) from exc
    except urllib.error.URLError as exc:
        raise DeliveryRoutingError("Routing service is unavailable.") from exc
    except (TimeoutError, OSError) as exc:
        raise DeliveryRoutingError("Routing service timed out or is unavailable.") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise DeliveryRoutingError("Routing service returned invalid data.") from exc


def geocode_address(address):
    if not address or len(address.strip()) < 5:
        raise DeliveryRoutingError("A complete delivery address is required.")
    result = _request_json(
        NOMINATIM_URL,
        {
            "q": address,
            "format": "jsonv2",
            "limit": 1,
            "countrycodes": "ph",
        },
    )
    if not isinstance(result, list) or not result:
        raise DeliveryRoutingError("The delivery address could not be located.")
    if not isinstance(result[0], dict):
        raise DeliveryRoutingError("The delivery address returned invalid coordinates.")
    try:
        latitude = float(result[0]["lat"])
        longitude = float(result[0]["lon"])
    except (KeyError, TypeError, ValueError) as exc:
        raise DeliveryRoutingError(
            "The delivery address returned invalid coordinates."
        ) from exc
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise DeliveryRoutingError("The delivery address returned invalid coordinates.")
    return latitude, longitude


def calculate_route(origin, stops, access_token=None):
    if not stops:
        raise DeliveryRoutingError("At least one delivery stop is required.")
    coordinates = [origin] + [
        (stop["latitude"], stop["longitude"]) for stop in stops
    ]
    coordinate_path = ";".join(
        f"{longitude:.7f},{latitude:.7f}"
        for latitude, longitude in coordinates
    )
    route_params = {
        "overview": "full",
        "geometries": "geojson",
        "steps": "true",
        "annotations": "false",
    }
    providers = []
    if access_token:
        providers.append(
            (
                "mapbox",
                f"{MAPBOX_ROUTE_URL}/{coordinate_path}",
                {"access_token": access_token, "alternatives": "false", **route_params},
            )
        )
    providers.extend(
        [
            (
                "osrm",
                f"{OSRM_ROUTE_URL}/{coordinate_path}",
                route_params,
            ),
            (
                "openstreetmap",
                f"{OSRM_FALLBACK_ROUTE_URL}/{coordinate_path}",
                route_params,
            ),
        ]
    )
    last_error = None
    result = None
    provider = None
    for candidate_provider, route_url, params in providers:
        try:
            candidate_result = _request_json(
                route_url,
                params,
                timeout=ROUTE_REQUEST_TIMEOUT,
            )
        except DeliveryRoutingError as exc:
            last_error = exc
            continue
        if (
            isinstance(candidate_result, dict)
            and candidate_result.get("code") == "Ok"
            and isinstance(candidate_result.get("routes"), list)
            and candidate_result["routes"]
        ):
            result = candidate_result
            provider = candidate_provider
            break
        last_error = DeliveryRoutingError(
            "The routing service could not calculate a road route."
        )
    if result is None:
        raise DeliveryRoutingError(
            "Road routing is temporarily unavailable. GPS tracking continues; try again shortly."
        ) from last_error

    route = result["routes"][0]
    if not isinstance(route, dict):
        raise DeliveryRoutingError("Routing service returned invalid route data.")
    route_geometry = route.get("geometry")
    geometry = (
        route_geometry.get("coordinates", [])
        if isinstance(route_geometry, dict)
        else []
    )
    if not isinstance(geometry, list) or len(geometry) < 2:
        raise DeliveryRoutingError("The route did not contain map geometry.")

    instructions = []
    distance_from_start = 0
    legs = route.get("legs", [])
    if not isinstance(legs, list):
        raise DeliveryRoutingError("Routing service returned invalid turn instructions.")
    for leg_index, leg in enumerate(legs):
        if not isinstance(leg, dict):
            raise DeliveryRoutingError(
                "Routing service returned invalid turn instructions."
            )
        for step in leg.get("steps", []):
            if not isinstance(step, dict):
                raise DeliveryRoutingError(
                    "Routing service returned invalid turn instructions."
                )
            maneuver = step.get("maneuver", {})
            if not isinstance(maneuver, dict):
                maneuver = {}
            maneuver_type = maneuver.get("type", "continue")
            modifier = maneuver.get("modifier", "")
            road_name = step.get("name") or ""
            road = f" onto {road_name}" if road_name else ""
            direction = f" {modifier}" if modifier else ""

            if maneuver_type == "arrive":
                instruction = "Arrive at your destination"
            elif maneuver_type == "uturn" or modifier == "uturn":
                instruction = f"Make a U-turn{road}"
            elif maneuver_type == "depart":
                instruction = f"Start the route{road}"
            elif maneuver_type in {"roundabout", "rotary"}:
                exit_number = maneuver.get("exit")
                if exit_number is not None:
                    instruction = f"At the roundabout, take exit {exit_number}{road}"
                else:
                    instruction = f"Enter the roundabout{direction}{road}"
            elif maneuver_type == "on ramp":
                instruction = f"Take the ramp{direction}{road}"
            elif maneuver_type == "off ramp":
                instruction = f"Take the exit{direction}{road}"
            elif maneuver_type == "merge":
                instruction = f"Merge{direction}{road}"
            elif maneuver_type == "fork":
                instruction = f"Keep{direction} at the fork{road}"
            elif maneuver_type == "end of road":
                instruction = f"At the end of the road, turn{direction}{road}"
            elif maneuver_type == "turn":
                instruction = f"Turn{direction}{road}"
            elif modifier:
                instruction = f"Continue{direction}{road}"
            else:
                instruction = f"Continue straight{road}"

            try:
                step_distance = max(0, float(step.get("distance", 0) or 0))
                step_duration = max(0, float(step.get("duration", 0) or 0))
            except (TypeError, ValueError) as exc:
                raise DeliveryRoutingError(
                    "Routing service returned invalid turn instructions."
                ) from exc
            if not math.isfinite(step_distance) or not math.isfinite(step_duration):
                raise DeliveryRoutingError(
                    "Routing service returned invalid turn instructions."
                )
            if instruction:
                instructions.append(
                    {
                        "instruction": instruction,
                        "distance": round(step_distance),
                        "duration": round(step_duration),
                        "distance_from_start": round(distance_from_start),
                        "stop_index": leg_index,
                    }
                )
            distance_from_start += step_distance

    try:
        total_distance = round(float(route.get("distance", 0) or 0))
        total_duration = round(float(route.get("duration", 0) or 0))
        normalized_geometry = [
            [float(latitude), float(longitude)]
            for longitude, latitude in geometry
        ]
    except (OverflowError, TypeError, ValueError) as exc:
        raise DeliveryRoutingError("Routing service returned invalid route data.") from exc
    if total_distance < 0 or total_duration < 0:
        raise DeliveryRoutingError("Routing service returned invalid route data.")
    if any(
        not math.isfinite(latitude)
        or not math.isfinite(longitude)
        or not -90 <= latitude <= 90
        or not -180 <= longitude <= 180
        for latitude, longitude in normalized_geometry
    ):
        raise DeliveryRoutingError("Routing service returned invalid route geometry.")

    return {
        "geometry": normalized_geometry,
        "distance_meters": total_distance,
        "duration_seconds": total_duration,
        "instructions": instructions,
        "provider": provider,
    }
