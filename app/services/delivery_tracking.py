from datetime import datetime, timedelta, timezone
from math import isfinite


LOCATION_FRESHNESS = timedelta(minutes=2)
MAX_LOCATION_ACCURACY_METERS = 150


def valid_coordinate(latitude, longitude):
    return (
        latitude is not None
        and longitude is not None
        and isfinite(latitude)
        and isfinite(longitude)
        and -90 <= latitude <= 90
        and -180 <= longitude <= 180
    )


def fresh_driver_location(driver, now=None):
    if driver is None or not valid_coordinate(
        driver.current_latitude,
        driver.current_longitude,
    ):
        return False
    updated_at = driver.location_updated_at
    if updated_at is None:
        return False
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    age = (now or datetime.now(timezone.utc)) - updated_at
    return timedelta(0) <= age <= LOCATION_FRESHNESS
