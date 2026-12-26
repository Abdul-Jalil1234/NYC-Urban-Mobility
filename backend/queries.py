"""Parameterized SQL helpers and the shared filter builder for the API (PostgreSQL dialect)."""

from typing import Any, List, Mapping, Tuple


def rnd(expr: str, digits: int) -> str:
    """Round an aggregate to `digits` decimals.

    PostgreSQL has no ROUND(double precision, integer), so the expression is cast to numeric
    first. The API's JSON encoder turns the resulting Decimal back into a plain number.
    """
    return f"ROUND(({expr})::numeric, {int(digits)})"


def build_trip_filters(args: Mapping[str, Any]) -> Tuple[str, List[Any]]:
    """Convert HTTP query parameters into a safe, parameterized SQL WHERE clause.

    Every value is passed as a bound parameter (never interpolated into the SQL string).

    Assumes query aliases:
      - trips as t
      - time_slots as ts
      - zones as pz (pickup zone)
      - zones as dz (dropoff zone)
    """
    clauses: List[str] = ["1=1"]
    params: List[Any] = []

    borough = (args.get("borough") or "").strip()
    if borough:
        clauses.append("pz.borough = %s")
        params.append(borough)

    pickup_zone_id = (args.get("pickup_zone_id") or "").strip()
    if pickup_zone_id.isdigit():
        clauses.append("t.pickup_zone_id = %s")
        params.append(int(pickup_zone_id))

    dropoff_zone_id = (args.get("dropoff_zone_id") or "").strip()
    if dropoff_zone_id.isdigit():
        clauses.append("t.dropoff_zone_id = %s")
        params.append(int(dropoff_zone_id))

    vendor_id = (args.get("vendor_id") or "").strip()
    if vendor_id.isdigit():
        clauses.append("t.vendor_id = %s")
        params.append(int(vendor_id))

    period_label = (args.get("period_label") or "").strip()
    if period_label:
        clauses.append("ts.period_label = %s")
        params.append(period_label)

    day_type = (args.get("day_type") or "").strip().lower()
    if day_type == "weekday":
        clauses.append("ts.is_weekend = 0")
    elif day_type == "weekend":
        clauses.append("ts.is_weekend = 1")

    passenger_count = (args.get("passenger_count") or "").strip()
    if passenger_count.isdigit():
        clauses.append("t.passenger_count = %s")
        params.append(int(passenger_count))

    float_filters = [
        ("min_distance", "t.distance_km >= %s"),
        ("max_distance", "t.distance_km <= %s"),
        ("min_duration", "t.trip_duration_sec >= %s"),
        ("max_duration", "t.trip_duration_sec <= %s"),
        ("min_speed", "t.avg_speed_kmh >= %s"),
        ("max_speed", "t.avg_speed_kmh <= %s"),
        ("min_fare", "t.estimated_fare_usd >= %s"),
        ("max_fare", "t.estimated_fare_usd <= %s"),
    ]
    for param_name, sql_expr in float_filters:
        raw_val = (args.get(param_name) or "").strip()
        if raw_val:
            try:
                val = float(raw_val)
            except ValueError:
                continue
            # float("nan") / float("inf") parse successfully but make no sense as bounds.
            if val != val or val in (float("inf"), float("-inf")):
                continue
            clauses.append(sql_expr)
            params.append(val)

    return " AND ".join(clauses), params


BASE_TRIP_JOINS = """
FROM trips t
JOIN time_slots ts ON t.time_slot_id = ts.time_slot_id
JOIN zones pz ON t.pickup_zone_id = pz.zone_id
JOIN zones dz ON t.dropoff_zone_id = dz.zone_id
JOIN vendors v ON t.vendor_id = v.vendor_id
"""
