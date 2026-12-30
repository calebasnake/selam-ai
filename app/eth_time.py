from datetime import date

ETH_MONTHS_AM = [
    "",
    "መስከረም",
    "ጥቅምት",
    "ኅዳር",
    "ታኅሣሥ",
    "ጥር",
    "የካቲት",
    "መጋቢት",
    "ሚያዝያ",
    "ግንቦት",
    "ሰኔ",
    "ሐምሌ",
    "ነሐሴ",
    "ጳጉሜ",
]

ETH_WEEKDAYS_AM = [
    "ሰኞ",
    "ማክሰኞ",
    "ረቡዕ",
    "ሐሙስ",
    "አርብ",
    "ቅዳሜ",
    "እሑድ",
]


def _jdn_from_gregorian(y: int, m: int, d: int) -> int:
    a = (14 - m) // 12
    yy = y + 4800 - a
    mm = m + 12 * a - 3
    return d + (153 * mm + 2) // 5 + 365 * yy + yy // 4 - yy // 100 + yy // 400 - 32045


def gregorian_to_ethiopian(g_date: date) -> tuple[int, int, int]:
    """Converts a Gregorian date to (eth_year, eth_month, eth_day)."""
    jdn = _jdn_from_gregorian(g_date.year, g_date.month, g_date.day)
    j_offset = 1723856
    r = (jdn - j_offset) % 1461
    n = (r % 365) + 365 * (r // 1460)
    year = 4 * ((jdn - j_offset) // 1461) + (r // 365) - (r // 1460)
    month = (n // 30) + 1
    day = (n % 30) + 1
    return year, month, day


def format_eth_date_am(g_date: date) -> str:
    """Returns e.g. 'ረቡዕ፣ ታኅሣሥ 21, 2019 ዓ.ም'."""
    ey, em, ed = gregorian_to_ethiopian(g_date)
    wd = ETH_WEEKDAYS_AM[g_date.weekday()]
    return f"{wd}፣ {ETH_MONTHS_AM[em]} {ed}, {ey} ዓ.ም"


def format_eth_time_am(time_24h: str) -> str:
    """Converts 'HH:MM' 24h EAT into Ethiopian clock + 24h, e.g. 'ከሰዓት 8:30 (14:30)'."""
    try:
        hour_str, minute_str = time_24h.strip().split(":")[:2]
        h = int(hour_str)
        m = int(minute_str)
    except Exception:
        return time_24h

    # Ethiopian day starts at 06:00 EAT (12:00 morning/night boundary)
    if 6 <= h < 12:
        period = "ከጠዋቱ"
        eth_h = h - 6
    elif 12 <= h < 18:
        period = "ከሰዓት"
        eth_h = h - 6
    elif 18 <= h < 24:
        period = "ከምሽቱ"
        eth_h = h - 18
    else:
        period = "ከሌሊቱ"
        eth_h = h + 6

    if eth_h == 0:
        eth_h = 12

    return f"{period} {eth_h}:{m:02d} ({h:02d}:{m:02d})"
