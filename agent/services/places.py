"""Best-effort country for a posting. Unknown stays blank, and blank never gets a visa answer."""
import re
from functools import lru_cache

COUNTRIES = {
    "US": ["united states", "usa", "u.s.", "us"], "GB": ["united kingdom", "uk", "england", "scotland", "wales", "london"],
    "IN": ["india", "bengaluru", "bangalore", "mumbai", "hyderabad", "delhi", "gurgaon", "gurugram", "pune", "chennai", "noida", "kolkata"],
    "CA": ["canada", "toronto", "vancouver", "montreal", "ottawa", "calgary", "edmonton", "ontario", "quebec", "british columbia"], "DE": ["germany", "berlin", "munich", "hamburg"],
    "FR": ["france", "paris"], "IE": ["ireland", "dublin"], "NL": ["netherlands", "amsterdam"],
    "ES": ["spain", "madrid", "barcelona"], "PT": ["portugal", "lisbon"], "IT": ["italy", "milan", "rome"],
    "CH": ["switzerland", "zurich", "zürich", "geneva"], "SE": ["sweden", "stockholm"], "DK": ["denmark", "copenhagen"],
    "NO": ["norway", "oslo"], "FI": ["finland", "helsinki"], "PL": ["poland", "warsaw", "krakow"],
    "AU": ["australia", "sydney", "melbourne"], "NZ": ["new zealand", "auckland"], "SG": ["singapore"],
    "JP": ["japan", "tokyo"], "KR": ["south korea", "korea", "seoul"], "IL": ["israel", "tel aviv"],
    "AE": ["united arab emirates", "uae", "dubai", "abu dhabi"], "BR": ["brazil", "são paulo", "sao paulo"],
    "MX": ["mexico", "mexico city"], "AT": ["austria", "vienna"], "BE": ["belgium", "brussels"],
    "CZ": ["czech republic", "czechia", "prague"], "RO": ["romania", "bucharest"], "ZA": ["south africa", "cape town"],
}
NAMES = {c: v[0].title() for c, v in COUNTRIES.items()} | {"US": "United States", "AE": "United Arab Emirates"}
US_STATES = ("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND "
             "OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC").split()
# Also country codes in common use: Indiana/India, Delaware/Germany, Illinois/Israel, Colorado/Colombia, Arkansas/Argentina.
TWO_MEANINGS = {"IN", "DE", "IL", "CO", "AR"}
US_PLACES = ["san francisco", "new york", "seattle", "austin", "boston", "chicago", "los angeles", "denver",
             "atlanta", "indianapolis", "philadelphia", "san diego", "san jose", "washington, dc", "palo alto", "mountain view", "california", "texas"]

# State names and cities that are not also well-known places abroad. Georgia and Washington need the comma in front.
US_NAMES = re.compile(r"(?<!\w)(?:" + "|".join("""alabama|alaska|arizona|arkansas|colorado|connecticut|delaware|florida|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky
louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|north carolina|north dakota|ohio
oklahoma|oregon|pennsylvania|rhode island|south carolina|south dakota|tennessee|utah|vermont|virginia|wisconsin|wyoming|washington,? d\\.?c\\.?
nyc|sf|bay area|brooklyn|manhattan|sunnyvale|san mateo|santa clara|dallas|houston|fort worth|san antonio|minneapolis|fremont|miami|tampa|orlando|milpitas|las vegas
salt lake city|ann arbor|redwood city|pittsburgh|cincinnati|cleveland|detroit|phoenix|scottsdale|tempe|raleigh|nashville|st\\. louis|kansas city|boulder|colorado springs
menlo park|cupertino|foster city|south san francisco|emeryville|santa monica|el segundo|long beach|irvine|sacramento|oakland|bellevue|redmond|kirkland|plano|mclean|reston
baltimore|bethesda|jersey city|hoboken|milwaukee|new orleans|silicon valley|u\\.?s\\.?a""".split("\n")) + r")(?!\w)|, (?:georgia|washington)(?!\w)")
# Only used to rule a place out. Countries above are not repeated here.
ELSEWHERE = re.compile(r"(?<!\w)(?:" + "|".join("""afghanistan|albania|algeria|angola|argentina|armenia|azerbaijan|baku|bahrain|bangladesh|dhaka|belarus|bolivia|bosnia|botswana|bulgaria|sofia|cambodia|cameroon
chile|santiago|china|beijing|shanghai|shenzhen|guangzhou|hangzhou|colombia|bogot[aá]|medell[ií]n|costa rica|croatia|zagreb|cyprus|dominican republic|ecuador|egypt|cairo|el salvador|estonia|tallinn|ethiopia
tbilisi|ghana|accra|greece|athens|guatemala|honduras|hong kong|hungary|budapest|iceland|indonesia|jakarta|iraq|jamaica|jordan|amman|kazakhstan|kenya|nairobi|kuwait|latvia|riga|lebanon|beirut
lithuania|vilnius|luxembourg|malaysia|kuala lumpur|malta|mauritius|moldova|mongolia|morocco|maroc|casablanca|mozambique|myanmar|nepal|nicaragua|nigeria|lagos|oman|pakistan|karachi|lahore|panama
paraguay|peru|lima|philippines|manila|qatar|doha|russia|moscow|rwanda|saudi arabia|riyadh|jeddah|senegal|serbia|belgrade|slovakia|bratislava|slovenia|ljubljana|sri lanka|colombo|taiwan|taipei|tanzania
thailand|bangkok|trinidad|tunisia|turkey|t[uü]rkiye|istanbul|uganda|ukraine|kyiv|uruguay|montevideo|uzbekistan|venezuela|vietnam|viet nam|hanoi|ho chi minh|zambia|zimbabwe
emea|europe|european union|eu|apac|asia|latam|latin america|middle east|africa|dach|nordics|bc|mississauga|manchester|bristol|edinburgh|buenos aires|bordeaux|toulouse|lyon|basel|darmstadt|frankfurt|cologne
stuttgart|new south wales|brisbane|perth|osaka|johannesburg|rio de janeiro|guadalajara|monterrey|porto|valencia|gothenburg|kfar saba|haifa|warszawa|wroc[lł]aw|gda[nń]sk|münchen""".split("\n")) + r")(?!\w)")


# The same few thousand places come up again and again in one search.
@lru_cache(2000)
def country_code(text):
    """'United States', 'USA' or 'us' -> 'US'. Blank for anything that is not a whole country."""
    low = text.strip().lower().removeprefix("the ")
    for code, names in COUNTRIES.items():
        if low in (names[0], code.lower()) or low in {"US": ("usa", "u.s.", "u.s.a.", "united states of america"), "GB": ("uk", "great britain")}.get(code, ()):
            return code
    return ""


@lru_cache(20_000)
def in_country(location, code, known=""):
    """True, False, or None when the text does not say. `known` is what the job system itself says."""
    found = countries_in(location)
    if code == known or code in found or code == "US" and US_NAMES.search((location or "").lower()):
        return True
    if known or found or ELSEWHERE.search((location or "").lower()):
        return False
    if code == "US" and re.search(r"(?:,\s*|\s)(?:CO|IN|IL|AR)(?!\w)|\w\s(?:" + "|".join(set(US_STATES) - TWO_MEANINGS) + r")(?!\w)", location or ""):
        return True  # "Aurora, CO", with no other country named, or "Tempe AZ"
    return None


@lru_cache(20_000)
def countries_in(text):
    low = (text or "").lower()
    found = {c for c, names in COUNTRIES.items() for n in names
             if n != "us" and re.search(rf"(?<!\w){re.escape(n)}(?!\w)", low)}
    # "US" only in capitals: "contact us" is not a country.
    if re.search(r"(?<![\w.])(US|U\.S\.)(?!\w)", text or ""):
        found.add("US")
    # State codes. A city that also exists abroad ("Dublin, CA") ends up with two countries, so stays unknown.
    for code in re.findall(rf",\s*({'|'.join(US_STATES)})(?!\w)", text or ""):
        if code not in found and code not in TWO_MEANINGS:
            found.add("US")
    if any(p in low for p in US_PLACES) or US_NAMES.search(low) and not ELSEWHERE.search(low):
        found.add("US")
    return frozenset(found)


def country_of(location):
    found = countries_in(location)
    codes = set(re.findall(rf",\s*({'|'.join(TWO_MEANINGS)})(?!\w)", location or ""))
    if "US" not in found and codes - found:
        return ""  # "Ottawa, IL" could be Illinois
    return next(iter(found)) if len(found) == 1 else ""
