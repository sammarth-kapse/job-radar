"""Which parts of the world a location string names.

Location fields are free text, so this reads them the way a person would: a country named
outright wins, then a US state, then a city everybody knows. One field can name several places
("London, New York"), so the answer is a set. An empty set means "cannot tell", and that never
counts against a job.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

US = "US"
EUROPE = "Europe"
ELSEWHERE = "elsewhere"

STATES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "district of columbia": "DC",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
    "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA",
    "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
    "puerto rico": "PR",
}  # fmt: skip
_CODES = "|".join(STATES.values())

_EUROPEAN = {
    "albania": "AL", "andorra": "AD", "austria": "AT", "belgium": "BE", "bosnia": "BA",
    "bulgaria": "BG", "croatia": "HR", "cyprus": "CY", "czech republic": "CZ", "czechia": "CZ",
    "denmark": "DK", "england": "GB", "estonia": "EE", "finland": "FI", "france": "FR",
    "germany": "DE", "deutschland": "DE", "great britain": "GB", "greece": "GR",
    "hungary": "HU", "iceland": "IS", "ireland": "IE", "italy": "IT", "latvia": "LV",
    "liechtenstein": "LI", "lithuania": "LT", "luxembourg": "LU", "malta": "MT",
    "moldova": "MD", "monaco": "MC", "montenegro": "ME", "netherlands": "NL",
    "north macedonia": "MK", "northern ireland": "GB", "norway": "NO", "poland": "PL",
    "portugal": "PT", "romania": "RO", "scotland": "GB", "serbia": "RS", "slovakia": "SK",
    "slovenia": "SI", "spain": "ES", "sweden": "SE", "switzerland": "CH", "ukraine": "UA",
    "united kingdom": "GB", "wales": "GB",
}  # fmt: skip
_OTHER = {
    "algeria": "DZ", "argentina": "AR", "armenia": "AM", "australia": "AU", "azerbaijan": "AZ",
    "bahrain": "BH", "bangladesh": "BD", "bolivia": "BO", "brazil": "BR", "brasil": "BR",
    "cambodia": "KH", "canada": "CA", "chile": "CL", "china": "CN", "colombia": "CO",
    "costa rica": "CR", "dominican republic": "DO", "ecuador": "EC", "egypt": "EG",
    "el salvador": "SV", "ethiopia": "ET", "ghana": "GH", "guatemala": "GT", "honduras": "HN",
    "hong kong": "HK", "india": "IN", "indonesia": "ID", "iraq": "IQ", "israel": "IL",
    "jamaica": "JM", "japan": "JP", "jordan": "JO", "kazakhstan": "KZ", "kenya": "KE",
    "kuwait": "KW", "lebanon": "LB", "malaysia": "MY", "mexico": "MX", "méxico": "MX",
    "morocco": "MA", "maroc": "MA",
    "nepal": "NP", "new zealand": "NZ", "nicaragua": "NI", "nigeria": "NG",
    "oman": "OM", "pakistan": "PK", "panama": "PA", "paraguay": "PY", "peru": "PE",
    "philippines": "PH", "qatar": "QA", "russia": "RU", "rwanda": "RW", "saudi arabia": "SA",
    "senegal": "SN", "singapore": "SG", "south africa": "ZA", "south korea": "KR",
    "korea": "KR", "sri lanka": "LK", "taiwan": "TW", "tanzania": "TZ", "thailand": "TH",
    "tunisia": "TN", "turkey": "TR", "türkiye": "TR", "uganda": "UG",
    "united arab emirates": "AE", "uae": "AE", "uruguay": "UY", "uzbekistan": "UZ",
    "venezuela": "VE", "vietnam": "VN", "viet nam": "VN", "zambia": "ZM", "zimbabwe": "ZW",
    "republic of georgia": "GE",
    # Wider than a country.
    "apac": "", "latam": "", "latin america": "", "asia": "", "africa": "", "middle east": "",
    "worldwide": "", "world wide": "", "global": "", "globally": "", "anywhere": "",
}  # fmt: skip
_COUNTRY_REGION = {name: EUROPE for name in _EUROPEAN} | {name: ELSEWHERE for name in _OTHER}
_ISO = {code: name for table in (_OTHER, _EUROPEAN) for name, code in table.items() if code}
_ISO |= {"GB": "united kingdom", "DE": "germany", "BR": "brazil", "KR": "south korea"}
_ISO3 = {
    "usa": US, "gbr": EUROPE, "deu": EUROPE, "fra": EUROPE, "nld": EUROPE, "irl": EUROPE,
    "pol": EUROPE, "esp": EUROPE, "ita": EUROPE, "che": EUROPE, "swe": EUROPE, "rou": EUROPE,
    "ind": ELSEWHERE, "can": ELSEWHERE, "chn": ELSEWHERE, "jpn": ELSEWHERE, "sgp": ELSEWHERE,
    "aus": ELSEWHERE, "mex": ELSEWHERE, "bra": ELSEWHERE, "isr": ELSEWHERE, "kor": ELSEWHERE,
    "twn": ELSEWHERE, "mys": ELSEWHERE, "phl": ELSEWHERE,
}  # fmt: skip

# Cities that are written without a country often enough to matter.
_CITIES_BY_COUNTRY = {
    "US": "ann arbor, arlington, atlanta, austin, bay area, bellevue, boston, boulder, brooklyn, "
    "burlingame, charlotte, chicago, cincinnati, cleveland, costa mesa, culver city, dallas, "
    "denver, detroit, el segundo, foster city, houston, indianapolis, irvine, kirkland, "
    "los angeles, madison, manhattan, mclean, menlo park, miami, milwaukee, minneapolis, "
    "mountain view, nashville, new york, new york city, nyc, oakland, palo alto, philadelphia, "
    "phoenix, pittsburgh, plano, pleasanton, raleigh, redmond, redwood city, reston, sacramento, "
    "salt lake city, san antonio, san diego, san francisco, san jose, san mateo, santa clara, "
    "santa monica, seattle, sf, silicon valley, south san francisco, st. louis, sunnyvale, tampa",
    "AT": "graz, vienna, wien",
    "BE": "antwerp, brussels, ghent, leuven",
    "BG": "sofia",
    "CH": "basel, bern, geneva, genève, lausanne, zug, zurich, zürich",
    "CZ": "brno, prague",
    "DE": "aachen, berlin, cologne, dresden, düsseldorf, frankfurt, hamburg, karlsruhe, köln, "
    "munich, münchen, nuremberg, nürnberg, stuttgart, walldorf",
    "DK": "aarhus, copenhagen, københavn",
    "EE": "tallinn",
    "ES": "barcelona, madrid, malaga, málaga, valencia",
    "FI": "espoo, helsinki, tampere",
    "FR": "grenoble, lille, lyon, nice, paris, sophia antipolis, toulouse",
    "GB": "belfast, bristol, edinburgh, glasgow, leeds, london, manchester, oxford",
    "GR": "athens",
    "HR": "zagreb",
    "HU": "budapest",
    "IE": "cork, dublin, galway, limerick",
    "IS": "reykjavik, reykjavík",
    "IT": "milan, milano, rome, turin",
    "LT": "vilnius",
    "LU": "luxembourg",
    "LV": "riga",
    "NL": "amsterdam, delft, eindhoven, rotterdam, the hague, utrecht",
    "NO": "oslo, trondheim",
    "PL": "gdansk, gdańsk, krakow, kraków, warsaw, warszawa, wroclaw, wrocław",
    "PT": "lisboa, lisbon, porto",
    "RO": "bucharest, cluj, cluj napoca, iasi",
    "RS": "belgrade",
    "SE": "gothenburg, göteborg, lund, malmö, stockholm",
    "SI": "ljubljana",
    "SK": "bratislava",
    "UA": "kyiv, lviv",
    "AE": "abu dhabi, dubai",
    "AM": "yerevan",
    "AR": "buenos aires",
    "AU": "brisbane, melbourne, perth, sydney",
    "BR": "rio de janeiro, sao paulo, são paulo",
    "CA": "alberta, british columbia, calgary, edmonton, kitchener, manitoba, markham, "
    "mississauga, montreal, montréal, nova scotia, ontario, ottawa, quebec, québec, toronto, "
    "vancouver, waterloo, winnipeg",
    "CL": "santiago",
    "CN": "beijing, chengdu, guangzhou, hangzhou, shanghai, shenzhen",
    "CO": "bogota, bogotá, medellin, medellín",
    "EG": "cairo",
    "GE": "tbilisi",
    "ID": "jakarta",
    "IL": "haifa, herzliya, jerusalem, tel aviv",
    "IN": "ahmedabad, bangalore, bengaluru, chennai, delhi, gurgaon, gurugram, hyderabad, "
    "kolkata, mumbai, new delhi, noida, pune",
    "JP": "kyoto, osaka, tokyo",
    "KE": "nairobi",
    "KR": "seoul",
    "MA": "casablanca",
    "MX": "cdmx, ciudad de méxico, guadalajara, mexico city, monterrey",
    "MY": "kuala lumpur, penang",
    "NG": "lagos",
    "NZ": "auckland",
    "PE": "lima",
    "PH": "manila",
    "QA": "doha",
    "SA": "riyadh",
    "TH": "bangkok",
    "TR": "istanbul",
    "TW": "hsinchu, taipei",
    "VN": "hanoi, ho chi minh",
    "ZA": "cape town, johannesburg",
}
_CITIES = {
    city: country for country, cities in _CITIES_BY_COUNTRY.items() for city in cities.split(", ")
}


def _words(names: Iterable[str], before: str = "") -> re.Pattern[str]:
    longest_first = sorted((re.escape(name) for name in names), key=len, reverse=True)
    return re.compile(rf"(?<!\w){before}({'|'.join(longest_first)})(?!\w)")


_US_WORDS = re.compile(r"\b(united states|usa|u\.s\.a?|estados unidos)(?!\w)")
_US_CODE = re.compile(r"(?<!\w)US(?!\w)")
_COUNTRY = _words(_COUNTRY_REGION, before="(?<!new )")  # New Mexico and New England are not abroad.
_WIDER_EUROPE = re.compile(r"\b(uk|u\.k\.?|eu|europe|emea|european union)\b")
_CITY = _words(_CITIES)
_STATE = _words(STATES)
_STATE_CODE = re.compile(rf"(?<!\w)({_CODES})(?!\w)")
_PROVINCE_CODE = re.compile(r",\s*(ON|QC|BC|AB|MB|NS|NB|SK)(?!\w)")
_ISO_AT_END = re.compile(r"(?:^|[,\-(]\s*)([A-Z]{2})\)?$")
_ISO3_WORD = re.compile(r"(?<!\w)([A-Z]{3})(?!\w)")


@lru_cache(maxsize=50_000)
def regions_of(place: str) -> frozenset[str]:
    """Any of `US`, `Europe` and `elsewhere`; empty when the words do not tell."""
    text = re.sub(r"\s+", " ", re.sub(r"[-_/|()]+", " ", place)).strip()
    low = text.lower()
    regions: set[str] = set()

    if _US_WORDS.search(low) or _US_CODE.search(text):
        regions.add(US)
    if _WIDER_EUROPE.search(low):
        regions.add(EUROPE)
    regions |= {_ISO3[m[1].lower()] for m in _ISO3_WORD.finditer(text) if m[1].lower() in _ISO3}
    # A country's name at the start and a state at the end is a town: "Lebanon, NJ", "Peru, IL".
    ending = re.search(rf"[ ,]({_CODES})(?: \d{{5}})?$", text)
    for match in _COUNTRY.finditer(low):
        if not (ending and match.start() == 0 and ending[1] != _iso_of(match[1])):
            regions.add(_COUNTRY_REGION[match[1]])
    cities = [(m.start(), _CITIES[m[1]]) for m in _CITY.finditer(low)]
    if regions:
        # "London, Singapore" is two places, while "London, ON, Canada" is one.
        return frozenset(
            regions | {r for c in _whole_cities(low, text) if (r := _region_of_code(c))}
        )

    if _PROVINCE_CODE.search(text):
        return frozenset({ELSEWHERE})
    # A state belongs to the city before it, so "Paris, TX" is in Texas. A code that is also
    # the city's own country means the country: "Toronto, CA", "Berlin, DE".
    states = [(m.start(), m[1]) for m in _STATE_CODE.finditer(text)]
    states += [(m.start(), STATES[m[1]]) for m in _STATE.finditer(low) if m[1] != "new york"]
    if low.startswith("ontario") and any(code == "CA" for _, code in states):
        return frozenset()  # In California or in Canada: both are written this way.
    for start, state in sorted(states):
        before = [city for city in cities if city[0] < start]
        beside = before[-1:] or (cities[:1] if start == 0 else [])
        if beside and beside[0][1] == state:
            continue
        regions.add(US)
        if before:
            cities.remove(before[-1])
    regions |= {region for _, code in cities if (region := _region_of_code(code))}
    if not regions and (code_at_end := _ISO_AT_END.search(place.strip())):
        region = _region_of_code(code_at_end[1])
        regions |= {region} if region else set()
    return frozenset(regions)


_WORLD = re.compile(r"\b(world ?wide|global(ly)?|anywhere)\b(?! in\b)", re.I)


def is_worldwide(place: str) -> bool:
    """ "Remote - Worldwide", but not "Anywhere in India" or "Global Office, Singapore"."""
    rest = _WORLD.sub(" ", place)
    return rest != place and not regions_of(rest)


_TITLE_END = re.compile(r"\s+[-–—|]\s+([^-–—|()]+)$|\(([^()]+)\)$")


def place_in_title(title: str) -> str:
    """`Software Engineer - Austin, TX` → `Austin, TX`; empty when the end names no place."""
    match = _TITLE_END.search(title.strip())
    ending = (match[1] or match[2]).strip() if match else ""
    return ending if regions_of(ending) else ""


_STATE_NEXT = re.compile(
    rf",?\s*(({_CODES}|ON|QC|BC|AB|MB|NS|NB|SK)(?!\w)"
    rf"|(?i:{'|'.join(STATES)}|ontario|quebec|british columbia)\b)"
)


def _whole_cities(low: str, text: str) -> list[str]:
    """Countries of the cities that stand for themselves: American ones, and all others that no
    state or province follows, because "London, ON" is not the London everybody knows."""
    return [
        _CITIES[match[1]]
        for match in _CITY.finditer(low)
        if _CITIES[match[1]] == "US" or not _STATE_NEXT.match(text, match.end())
    ]


def _iso_of(country: str) -> str:
    return _EUROPEAN.get(country) or _OTHER.get(country) or ""


def _region_of_code(code: str) -> str | None:
    if code == "US":
        return US
    name = _ISO.get(code)
    return _COUNTRY_REGION[name] if name else None


def with_country(place: str, country: str) -> str:
    """Add the country a source gives separately, unless the place already tells."""
    place, country = place.strip(), country.strip()
    if len(country) == 2:
        country = "United States" if country.upper() == "US" else _ISO.get(country.upper(), "")
        country = country.title() if country.islower() else country
    if not place or not country or country.lower() in place.lower():
        return place or country
    if regions_of(place) & regions_of(country):
        return place
    return f"{place}, {country}"
