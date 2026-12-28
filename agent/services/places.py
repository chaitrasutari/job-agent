"""Best-effort country for a posting. Unknown stays blank, and blank never gets a visa answer."""
import re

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
    if any(p in low for p in US_PLACES):
        found.add("US")
    return found


def country_of(location):
    found = countries_in(location)
    codes = set(re.findall(rf",\s*({'|'.join(TWO_MEANINGS)})(?!\w)", location or ""))
    if "US" not in found and codes - found:
        return ""  # "Ottawa, IL" could be Illinois
    return found.pop() if len(found) == 1 else ""
