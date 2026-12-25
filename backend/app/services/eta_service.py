import math

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.catalog import Restaurant

EARTH_RADIUS_KM = 6371.0

# Initial simulation defaults:
# - Detour factor accounts for urban road routing vs. straight-line distance.
# - Average speed reflects typical two-wheeler urban delivery speed.
# - Dispatch buffer covers order confirmation and rider handoff.
DEFAULT_DETOUR_FACTOR = 1.3
DEFAULT_AVG_SPEED_KMH = 25.0
DEFAULT_DISPATCH_BUFFER_MINUTES = 5


def _validate_coordinates(lat: float, lng: float) -> None:
    """Validate that latitude and longitude are finite and within geographic bounds."""
    if not (math.isfinite(lat) and math.isfinite(lng)):
        raise ValueError("Coordinates must be finite numbers.")
    if not (-90.0 <= lat <= 90.0):
        raise ValueError(f"Latitude must be between -90 and 90, got {lat}.")
    if not (-180.0 <= lng <= 180.0):
        raise ValueError(f"Longitude must be between -180 and 180, got {lng}.")


def get_city_centroid(db: Session, city: str) -> tuple[float, float]:
    """Return the average (lat, lng) of restaurants in the given city."""
    cleaned_city = city.strip()
    if not cleaned_city:
        raise ValueError("City must not be empty.")

    stmt = select(func.avg(Restaurant.lat), func.avg(Restaurant.lng)).where(
        func.lower(Restaurant.city) == cleaned_city.lower()
    )
    avg_lat, avg_lng = db.execute(stmt).one()
    if avg_lat is None or avg_lng is None:
        raise ValueError(f"No restaurants found for city: {cleaned_city}")

    return float(avg_lat), float(avg_lng)


def haversine_distance_km(
    lat1: float,
    lng1: float,
    lat2: float,
    lng2: float,
) -> float:
    """Compute straight-line great-circle distance in kilometres between two points."""
    _validate_coordinates(lat1, lng1)
    _validate_coordinates(lat2, lng2)

    if lat1 == lat2 and lng1 == lng2:
        return 0.0

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    a = min(1.0, max(0.0, a))
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return EARTH_RADIUS_KM * c


def calculate_delivery_eta_minutes(
    min_prep_minutes: int,
    user_lat: float,
    user_lng: float,
    restaurant_lat: float,
    restaurant_lng: float,
    *,
    detour_factor: float = DEFAULT_DETOUR_FACTOR,
    avg_speed_kmh: float = DEFAULT_AVG_SPEED_KMH,
    dispatch_buffer_minutes: int = DEFAULT_DISPATCH_BUFFER_MINUTES,
) -> int:
    """Calculate rounded-up delivery ETA in minutes from prep time and coordinates."""
    if isinstance(min_prep_minutes, bool) or not isinstance(min_prep_minutes, int) or min_prep_minutes < 0:
        raise ValueError("min_prep_minutes must be a non-negative integer.")
    if not math.isfinite(detour_factor) or detour_factor <= 0:
        raise ValueError("detour_factor must be a positive finite number.")
    if not math.isfinite(avg_speed_kmh) or avg_speed_kmh <= 0:
        raise ValueError("avg_speed_kmh must be a positive finite number.")
    if (
        isinstance(dispatch_buffer_minutes, bool)
        or not isinstance(dispatch_buffer_minutes, int)
        or dispatch_buffer_minutes < 0
    ):
        raise ValueError("dispatch_buffer_minutes must be a non-negative integer.")

    distance_km = haversine_distance_km(
        user_lat,
        user_lng,
        restaurant_lat,
        restaurant_lng,
    )
    road_distance_km = distance_km * detour_factor
    travel_minutes = (road_distance_km / avg_speed_kmh) * 60.0
    total_minutes = min_prep_minutes + dispatch_buffer_minutes + travel_minutes
    return math.ceil(total_minutes)
