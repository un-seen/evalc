"""Decode a raw airport weather report (METAR) into the values the US National Weather Service publishes.

Every field comes back as {"value": v, "accept": bool}. A field is accepted only when the report holds
exactly one well-formed group for it and the numbers in that group are physically possible.
"""
import re
from fractions import Fraction

KNOTS_PER_UNIT = {"KT": 1.0, "MPS": 3600 / 1852, "KMH": 1 / 1.852}
METRES_PER_MILE = 1609.344
HPA_PER_INCH = 33.8639

# Speeds have two digits, or three from 100 up, so a mistyped group such as 050006KT is not read as wind.
SPEED = r"\d{2}|[1-9]\d{2}"
WIND = re.compile(rf"(\d{{3}}|VRB)({SPEED})(?:G({SPEED}))?(KT|MPS|KMH)")
MILES = re.compile(r"([MP]?)(?:(\d+) )?(\d+)(?:/(\d+))?SM")
METRES = re.compile(r"(\d{4})(?:NDV)?")
TEMPERATURES = re.compile(r"(M?\d{2})/(M?\d{2})?")
EXACT_TEMPERATURES = re.compile(r"T([01])(\d{3})([01])(\d{3})")
PRESSURE = re.compile(r"([AQ])(\d{4})")

# Forecast sections that can follow the observation; their wind and visibility are not observed values.
FORECAST = re.compile(r" (?:NOSIG|TEMPO|BECMG|INTER)\b")


def answer(value, accept=True):
    return {"value": value, "accept": accept}


def unsure(value=None):
    return answer(value, False)


def number(x, digits=0):
    """Round, and return a whole result as an int."""
    x = round(x, digits)
    return int(x) if x == int(x) else x


def groups(pattern, text):
    """Every whole space-delimited group in the text that matches the pattern."""
    return list(re.finditer(rf"(?<!\S)(?:{pattern.pattern})(?!\S)", text))


def split_report(report):
    """Return the observation and the remarks, leaving out any forecast."""
    text = " ".join(report.upper().rstrip("= \n").split())
    body, _, remarks = text.partition(" RMK")
    return FORECAST.split(body)[0], remarks


def read_wind(body):
    found = groups(WIND, body)
    if len(found) != 1:
        # Slashes in place of the wind say that the station did not measure it.
        missing = not found and re.search(r"(?<!\S)/{5}(?:KT|MPS|KMH)(?!\S)", body) is not None
        return [answer(None, missing)] * 3
    direction, speed, gust, unit = found[0].groups()
    speed, gust = int(speed), int(gust) if gust else None
    plausible = (direction == "VRB" or int(direction) <= 360) and (gust is None or gust > speed)
    if direction != "VRB":
        direction = str(int(direction))  # published without leading zeros: 070 is "70"
    knots = [None if v is None else number(v * KNOTS_PER_UNIT[unit]) for v in (speed, gust)]
    return [answer(v, plausible) for v in (direction, *knots)]


def two_decimals(miles):
    """Published form of a distance. An exact half such as 1/8 (0.125) could round either way, so hold it."""
    tie = isinstance(miles, Fraction) and (miles * 1000) % 10 == 5
    return answer(f"{float(miles):.2f}".rstrip("0").rstrip("."), not tie)


def read_visibility(body):
    if "CAVOK" in body.split():
        return answer("6+")  # "ceiling and visibility OK" means 10 km or more

    miles, metres = groups(MILES, body), groups(METRES, body)
    if len(miles) == 1 and not metres:
        bound, whole, top, bottom = miles[0].groups()
        if bottom == "0" or (whole and not bottom):
            return unsure()
        value = int(whole or 0) + Fraction(int(top), int(bottom or 1))
        if bound == "P":
            return answer(f"{value}+", value.denominator == 1)
        # 10SM is the most that US stations report, so it is published as "10 or more" for every station,
        # although Canadian stations do report larger distances (15SM is "15").
        # "Less than" (M1/4SM) is published as the plain number.
        return answer("10+") if value == 10 else two_decimals(value)
    if len(metres) == 1 and not miles:
        distance = int(metres[0][1])
        return answer("6+") if distance == 9999 else two_decimals(distance / METRES_PER_MILE)
    return unsure()


def celsius(text):
    return None if text is None else int(text.replace("M", "-"))


def celsius_from_tenths(sign, tenths):
    return number(int(tenths) / (-10 if sign == "1" else 10), 1)


def read_temperatures(body, remarks):
    found = groups(TEMPERATURES, body)
    if len(found) != 1:
        return [unsure(), unsure()]
    rounded = [celsius(t) for t in found[0].groups()]

    # The remarks of US reports repeat both values in tenths (T10941106 is -9.4 and -10.6); those are published.
    exact = groups(EXACT_TEMPERATURES, remarks)
    if len(exact) == 1:
        sign_t, tenths_t, sign_d, tenths_d = exact[0].groups()
        values = [celsius_from_tenths(sign_t, tenths_t), celsius_from_tenths(sign_d, tenths_d)]
    else:
        values = rounded

    results = []
    for value, whole in zip(values, rounded):
        agrees = value is not None and whole is not None and abs(value - whole) <= 0.6
        results.append(answer(value, agrees and -80 <= value <= 60 and len(exact) < 2))
    temperature, dewpoint = values
    if dewpoint is not None and dewpoint > temperature:  # air cannot be cooler than its dew point
        results = [unsure(v) for v in values]
    return results


def read_pressure(body):
    values = []
    for unit, digits in (m.groups() for m in groups(PRESSURE, body)):
        values.append(int(digits) if unit == "Q" else number(int(digits) / 100 * HPA_PER_INCH, 1))
    if not values:
        return unsure()
    consistent = max(values) - min(values) <= 1  # a few stations give both units
    return answer(values[0], consistent and 870 <= values[0] <= 1090)


def run(input):
    body, remarks = split_report(input["report"])
    wind_from, wind_knots, gust_knots = read_wind(body)
    temperature, dewpoint = read_temperatures(body, remarks)
    return {
        "wind_from": wind_from,
        "wind_knots": wind_knots,
        "gust_knots": gust_knots,
        "visibility_miles": read_visibility(body),
        "temperature_c": temperature,
        "dewpoint_c": dewpoint,
        "pressure_hpa": read_pressure(body),
    }
