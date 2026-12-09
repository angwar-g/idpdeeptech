import json
import re
import unicodedata
from pathlib import Path
from difflib import SequenceMatcher

INPUT_JSON = Path("1_actor_results.json")
OUTPUT_JSON = Path("2_actor_nodes.json")

ENTITY_LIKE_STATUSES = {
    "entity",
    "actor",
    "country",
    "individual",
    "institutional",
    "university",
    "universities",
    "research institute",
    "research institutes",
    "company",
    "large enterprise",
    "small and medium-sized enterprise",
    "financial support institution",
    "business support institution",
    "national government institutions",
    "sub-national government institutions",
    "supranational government institutions",
    "non-governmental and non-profit organizations",
    "joint_research_center",
}


NON_ENTITY_STATUSES = {
    "not_actor",
    "not_specific",
    "technology",
    "location_only",
}


VALID_CATEGORIES = {
    "universities",
    "research institutes",
    "vocational training institutions",
    "small and medium-sized enterprises",
    "large enterprises",
    "corporate labs",
    "national government institutions",
    "sub-national government institutions",
    "supranational government institutions",
    "media and cultural institutions",
    "user communities",
    "non-governmental and non-profit organizations",
    "joint research centers",
    "business support institutions",
    "financial support institutions",
    "entrepreneurial scientist",
    "innovation organizer",
    "individual",
    "country",
    "other",
}


CATEGORY_PRIORITY = {
    "national government institutions": 100,
    "sub-national government institutions": 95,
    "supranational government institutions": 90,
    "universities": 85,
    "research institutes": 80,
    "large enterprises": 75,
    "small and medium-sized enterprises": 70,
    "corporate labs": 65,
    "financial support institutions": 60,
    "business support institutions": 55,
    "joint research centers": 50,
    "non-governmental and non-profit organizations": 45,
    "entrepreneurial scientist": 40,
    "innovation organizer": 35,
    "individual": 30,
    "country": 25,
    "other": 10,
}


def normalize_text(value: str) -> str:
    value = str(value).lower().strip()
    value = value.replace("’", "'").replace("‘", "'")
    value = value.replace("“", '"').replace("”", '"')
    value = re.sub(r"^the\s+", "", value)
    value = re.sub(r"^prc'?s\s+", "", value)
    value = re.sub(r"\([^)]*\)", "", value)
    value = re.sub(r"[^a-z0-9\s]", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def display_clean(value: str) -> str:
    value = str(value).strip()
    # Strip markdown link syntax. Web scrapers (crawl4ai) convert HTML anchors
    # to markdown `[text](url)` before feeding to the LLM, and the LLM
    # sometimes extracts the whole markdown string as an "entity" (e.g. from
    # AWS Marketplace nav menus). We keep just the display text.
    #   [Automotive Data](https://aws.amazon.com/marketplace/...) -> Automotive Data
    #   [Foo Bar]                                                 -> Foo Bar
    # Bare URLs (no brackets) are left alone; the merge-level URL-drop rule
    # catches those.
    value = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", value)
    value = re.sub(r"^\[([^\]]+)\]$", r"\1", value)
    value = re.sub(r"^The\s+", "", value)
    return value.strip()


def extract_aliases(entity: str) -> list[str]:
    entity = display_clean(entity)
    aliases = {entity}

    # Full Name (ABBR)
    m = re.search(r"^(.*?)\s*\((.*?)\)$", entity)
    if m:
        full = m.group(1).strip()
        abbrev = m.group(2).strip()
        if full:
            aliases.add(full)
        # The parenthesis is not always an abbreviation: "Kipu Quantum
        # (Germany)", "Royal Navy (UK)", "United Kingdom (UK Research and
        # Innovation)". A country and a non-country are never two names of
        # the same actor; taking the country as an alias merged the country
        # into the company here and, in merge_all.py, sent every edge of
        # "Germany" to "Kipu Quantum". A name in another script ("Japan
        # (日本)") is kept: it is the same name, see alias_match_key().
        if abbrev and (not normalize_text(abbrev)
                       or is_country_name(full) == is_country_name(abbrev)):
            aliases.add(abbrev)

    # Possessive institution, e.g. CAS's Innovation Academy...
    possessive = re.sub(r"^([A-Z]{2,})'s\s+", r"\1 ", entity)
    aliases.add(possessive)

    # Co. suffix normalization
    aliases.add(re.sub(r"\s+Co\.$", "", entity).strip())

    return sorted(a for a in aliases if a)


def normalize_status(record: dict) -> str:
    status = str(record.get("status", "")).lower().strip()
    category = str(record.get("category", "")).lower().strip()

    if status in ENTITY_LIKE_STATUSES:
        return "entity"

    if category in VALID_CATEGORIES and category not in {"other"}:
        return "entity"

    if status in NON_ENTITY_STATUSES:
        return status

    return status or "unknown"

CATEGORY_OVERRIDES = {
    "state council": "national government institutions",
    "prc state council": "national government institutions",
    "prc s state council": "national government institutions",
    "national development and reform commission": "national government institutions",
    "beijing municipal government": "sub-national government institutions",
}

def normalize_category(record: dict) -> str:
    entity_key = normalize_text(record.get("entity", ""))
    if entity_key in CATEGORY_OVERRIDES:
        return CATEGORY_OVERRIDES[entity_key]

    category = str(record.get("category", "")).strip()

    aliases = {
        "Null": "Null",
        "unknown": "unknown",
        "large enterprise": "large enterprises",
        "small and medium-sized enterprise": "small and medium-sized enterprises",
        "research institute": "research institutes",
        "university": "universities",
        "government body": "national government institutions",
        "financial support institution": "financial support institutions",
        "business support institution": "business support institutions",
        "joint_research_center": "joint research centers",
        "individuals": "individual",
    }

    return aliases.get(category, category)

# NOTE: an earlier, unused definition of this set also listed "users" and
# "stakeholders"; it was shadowed by this one, so the effective behaviour has
# always been this list. Kept as-is on purpose.
GENERIC_FRAGMENT_KEYS = {
    "center", "centre", "institute", "university",
    "laboratory", "lab", "companies", "institutions",
    "researchers", "scientists", "suppliers"
}

# ---------------------------------------------------------------------------
# Generic class names
# ---------------------------------------------------------------------------
# Names that describe a class of actors, not one named actor ("startups",
# "member states", "Partners", "institutions of higher education", "the
# office"). generic_class_reason() decides from the name alone:
#   - a single word that is a plural class noun, in any case ("Partners",
#     "SMBs", "Universities");
#   - an all-lower-case name (named actors are written with capitals) whose
#     head noun is a plural class noun ("member states", "key players in the
#     tech industry", "institutions of higher education");
#   - an all-lower-case name that ends in a singular institutional noun and has
#     no "of ..." tail ("the office", "the executive committee", "legislature").
#     With a tail it may be a lower-cased real name ("office of science and
#     technology policy"), so it is kept;
#   - a few class phrases that the LLM writes with capitals (GENERIC_CLASS_NAMES).
# Capitalised multi-word names are never matched by the head-noun rules:
# "EQT Partners", "Legislative Budget Board", "Finance Ministers" stay.
# clean_interactions.is_vague_endpoint() uses the same function, so edges to
# these names are dropped together with the nodes.

GENERIC_CLASS_PLURALS = {
    "startups", "start-ups", "smes", "smbs", "companies", "firms", "businesses",
    "enterprises", "corporations", "players", "states", "universities",
    "colleges", "schools", "institutes", "institutions", "centers", "centres",
    "labs", "laboratories", "agencies", "authorities", "ministries",
    "departments", "governments", "organizations", "organisations", "bodies",
    "entities", "partners", "members", "stakeholders", "users", "customers",
    "clients", "investors", "funds", "vendors", "suppliers", "providers",
    "manufacturers", "operators", "developers", "programmers", "engineers",
    "scientists", "researchers", "experts", "academics", "professors",
    "students", "people", "citizens", "leaders", "executives", "officials",
    "legislators", "co-legislators", "lawmakers", "policymakers",
    "communities", "industries", "countries", "nations", "regions", "sectors",
    "actors", "groups", "teams",
}
# "government", "ministry", "cabinet", "parliament", "state" are left out on
# purpose: merge_rewrites.json renames them per source ("government" in
# Japan25.pdf -> "Japan Government") and drops them elsewhere.
GENERIC_CLASS_SINGULARS = {
    "startup", "start-up", "sme", "smb", "company", "firm", "business",
    "enterprise", "player", "institution", "lab", "laboratory", "agency",
    "authority", "department", "organization",
    "organisation", "body", "entity", "partner", "member", "customer", "client",
    "investor", "fund", "vendor", "supplier", "provider", "manufacturer",
    "operator", "office", "committee", "legislature", "community", "industry",
    "academia", "sector", "team", "group", "university", "college", "school",
    "institute", "center", "centre",
}
# Class phrases written with capitals, compared on normalize_text().
GENERIC_CLASS_NAMES = {
    "member states", "eu member states", "co legislators",
}
_HEAD_STOP_WORDS = {
    "of", "in", "for", "at", "from", "with", "on", "across", "within", "under",
    "to", "by",
}
_LEADING_DETERMINERS_RE = re.compile(
    r"^(?:the|a|an|our|their|its|these|those|other|all)\s+", flags=re.I
)


def generic_class_reason(entity: str) -> str:
    """Reason string if `entity` names a class of actors, else ""."""
    raw = re.sub(r"\*+", "", str(entity or "")).strip()
    if normalize_text(raw) in GENERIC_CLASS_NAMES:
        return "generic_class_name"
    core = re.sub(r"\([^()]*\)", " ", raw)
    core = re.sub(r"\s+", " ", core).strip(" .,;:")
    core = _LEADING_DETERMINERS_RE.sub("", core)
    words = core.split()
    if not words:
        return ""
    if len(words) == 1 and words[0].lower().strip(".,;:'’") in GENERIC_CLASS_PLURALS:
        return "single_plural_class_noun"
    letters = [c for c in core if c.isalpha()]
    if not letters or any(c.isupper() for c in letters):
        return ""
    lowered = [w.lower().strip(".,;:'’") for w in words]
    cut = next((i for i, w in enumerate(lowered) if i > 0 and w in _HEAD_STOP_WORDS), len(lowered))
    head = lowered[cut - 1]
    if head in GENERIC_CLASS_PLURALS:
        return "lowercase_plural_class_noun"
    if head in GENERIC_CLASS_SINGULARS and cut == len(lowered):
        return "lowercase_singular_class_noun"
    return ""


def is_generic_class_name(entity: str) -> bool:
    return bool(generic_class_reason(entity))

# ---------------------------------------------------------------------------
# Composite-name rule
# ---------------------------------------------------------------------------
# The LLM is told to emit "Actor A and Actor B" as two actors, but sometimes
# returns the concatenation as one entity. The old filter rejected EVERY name
# containing " and " or "&", which also deleted single organisations such as
# "Science and Technology Facilities Council (STFC)", "UK Research and
# Innovation (UKRI)", "Ministry of Science and ICT" or "Johnson & Johnson".
#
# composite_analysis() decides, deterministically and from the name (plus
# optionally the record's category), whether a name containing a conjunction
# is one actor or a concatenation / generic phrase. Tuned on every entity the
# old filter rejected in pdf/site/news 1_actor_results.json (see
# pipeline/tests/test_clean_actors_composite.py for examples). Decisions:
#   "single"     - one actor (kept)
#   "ambiguous"  - kept, but flagged needs_review / possible_composite_actor
#   "pair"       - two actors glued together (dropped; splitting is not done)
#   "generic"    - not a named actor at all, e.g. "small and medium-sized
#                  enterprises", "relevant ministries and agencies" (dropped)

# Always a concatenation, whatever the surrounding words.
COMPOSITE_PATTERNS = [
    r"\bin collaboration with\b",
    r"\btogether with\b",
    r"\bas well as\b",
]

# A conjunction is " and " or " & " with whitespace on both sides. Tight
# ampersands (AT&T, R&D, Alice&Bob, MS&AD, Texas A &M) are part of a name.
_CONJ_RE = re.compile(r"\s+(and|&)\s+", flags=re.I)

# Head nouns that make a side look like a complete organisation name.
_ORG_HEAD_WORDS = {
    "university", "universities", "college", "school", "faculty", "academy",
    "institute", "institution", "laboratory", "laboratories", "lab", "labs",
    "center", "centre", "centres", "centers", "observatory", "hub",
    "ministry", "department", "agency", "council", "commission", "committee",
    "office", "bureau", "administration", "authority", "directorate",
    "secretariat", "government", "parliament", "senate",
    "foundation", "fund", "association", "society", "federation", "consortium",
    "alliance", "network", "organisation", "organization", "corporation",
    "company", "inc", "ltd", "llc", "gmbh", "plc", "group", "holdings",
    "facility", "team", "unit", "branch", "division", "cluster", "park",
    "board", "forum", "club", "chamber", "service", "agency",
}

# Field-of-study / topic words: a side made of these is a subject area, not
# an actor ("Science and Technology", "Trade and Industry").
_TOPIC_WORDS = {
    "science", "sciences", "scientific", "technology", "technologies",
    "technological", "engineering", "research", "innovation", "development",
    "information", "communication", "communications", "computing",
    "computation", "computational", "computer", "physics", "physical",
    "mathematics", "chemistry", "chemical", "biology", "biomedical",
    "materials", "energy", "energies", "industry", "industrial", "trade",
    "commerce", "education", "health", "security", "defence", "defense",
    "space", "spaceflight", "data", "software", "hardware", "systems",
    "design", "manufacturing", "control", "simulation", "simulations",
    "processing", "applications", "applied", "policy", "strategy", "economy",
    "economic", "finance", "financial", "affairs", "resources", "environment",
    "culture", "sports", "arts", "humanities", "quantum", "nano",
    "nanoscience", "nanotechnology", "photonics", "optics", "optical",
    "electronics", "electrical", "marketing", "logistics", "entertainment",
    "media", "services", "solutions", "fabrication", "characterization",
    "planning", "evaluation", "standards", "metrology", "networking",
    "networks", "sensors", "sensing", "infrastructure", "aerospace",
    "telecommunications", "ict", "ai", "it", "r&d", "stem", "climate",
    "transport", "employment", "labour", "labor", "social", "tourism",
    "productivity", "computer", "theoretical", "advanced", "digital",
    "digitalisation", "digitalization", "public", "higher", "further",
    "business", "enterprise", "investment", "intelligence", "artificial",
    "executive", "radio", "television", "broadcasting", "training",
    "certification", "civil", "national", "federal", "international",
    "central", "regional", "joint", "global",
}

# Acronyms that name a field rather than an actor ("Ministry of Science and ICT").
_TOPIC_ACRONYMS = {"ICT", "IT", "AI", "ML", "STEM", "IOT", "HPC", "QIS", "SMES"}

# Final words that make the whole name a class of actors, not one actor.
_GENERIC_PLURAL_END = {
    "universities", "colleges", "institutes", "institutions", "agencies",
    "departments", "ministries", "companies", "enterprises", "organizations",
    "organisations", "governments", "partners", "experts", "developers",
    "scientists", "researchers", "countries", "sectors", "stakeholders",
    "centers", "centres", "firms", "startups", "members", "societies",
    "authorities", "stakeholder", "users",
}

# Job titles: "President and CEO", "Founder & CEO" is one person's title.
_TITLE_WORDS = {
    "ceo", "cto", "cfo", "coo", "cso", "cio", "president", "founder",
    "co-founder", "cofounder", "chairman", "chair", "chairwoman", "director",
    "chief", "officer", "minister", "secretary", "svp", "vp", "evp", "head",
    "lead", "manager", "executive", "deputy", "general", "partner",
}

# Names that look like two actors but are one (checked on the lowercased,
# parenthesis-free name).
_KNOWN_SINGLE_NAMES = {
    "alice and bob", "johnson and johnson", "procter and gamble",
    "the globe and mail", "globe and mail", "marks and spencer",
    "markets and markets",
}

# "State of Illinois", "the City of Chicago": complete actor names even though
# "state"/"city" are not head nouns elsewhere ("State Betting").
_JURISDICTION_RE = re.compile(
    r"^(?:the\s+)?(?:state|city|province|republic|kingdom|government|county|"
    r"municipality|region)\s+of\s+[A-Z]",
    flags=re.I,
)

# Firm-name continuations after "&": "Bain & Company", "Rigetti & Co".
_FIRM_SUFFIX_WORDS = {"co", "co.", "company", "associates", "sons", "partners"}

_COUNTRY_NAMES = {
    "afghanistan", "argentina", "australia", "austria", "belgium", "brazil",
    "bulgaria", "canada", "chile", "china", "croatia", "czechia", "denmark",
    "egypt", "england", "estonia", "finland", "france", "germany", "greece",
    "hungary", "iceland", "india", "indonesia", "iran", "ireland", "israel",
    "italy", "japan", "korea", "south korea", "latvia", "lithuania",
    "luxembourg", "malaysia", "mexico", "netherlands", "new zealand", "nigeria",
    "norway", "pakistan", "poland", "portugal", "qatar", "romania", "russia",
    "saudi arabia", "scotland", "singapore", "slovakia", "slovenia",
    "south africa", "spain", "sweden", "switzerland", "taiwan", "thailand",
    "turkey", "türkiye", "ukraine", "united kingdom", "united states", "usa",
    "uk", "us", "vietnam", "wales", "europe", "uae",
}

# Extra spellings of countries for is_country_name() (compared on
# normalize_text(), which drops dots and a leading "the").
_COUNTRY_NAME_VARIANTS = {
    "u s", "u s a", "u k", "united states of america", "america", "great britain",
    "britain", "people s republic of china", "prc", "republic of korea",
    "north korea", "deutschland", "czech republic", "united arab emirates",
    "russian federation", "hong kong", "european union", "eu", "philippines",
    "kenya", "colombia", "peru",
}


def is_country_name(text: str) -> bool:
    key = normalize_text(text)
    return key in _COUNTRY_NAMES or key in _COUNTRY_NAME_VARIANTS


# Well-known actors that appear as bare one-word names in pairs
# ("Google and IBM"). Only consulted for short bare sides.
_KNOWN_ACTOR_NAMES = {
    "google", "ibm", "microsoft", "amazon", "aws", "intel", "nvidia", "apple",
    "meta", "honeywell", "quantinuum", "ionq", "rigetti", "d-wave", "psiquantum",
    "xanadu", "pasqal", "alibaba", "baidu", "tencent", "huawei", "samsung",
    "toshiba", "fujitsu", "nec", "hitachi", "mit", "harvard", "stanford",
    "caltech", "oxford", "cambridge", "cern", "nasa", "darpa", "nist", "nsf",
    "doe", "boeing", "airbus", "lockheed", "nokia", "ericsson", "siemens",
    "bosch", "infineon", "thales", "atos", "accenture", "deloitte",
}

_GENERIC_AFTER_CONJ_RE = re.compile(
    r"\s(?:and|&)\s+(?:other|others|related|like-minded|various|several|many|"
    r"relevant|its|their)\b",
    flags=re.I,
)


def _strip_parentheticals(text: str) -> str:
    prev = None
    while prev != text:
        prev = text
        text = re.sub(r"\([^()]*\)", " ", text)
    text = text.replace("(", " ").replace(")", " ")
    return re.sub(r"\s+", " ", text).strip()


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[\s/]+", text) if w]


def _bare(word: str) -> str:
    return word.strip(".,;:'’\"*").lower().removesuffix("'s").removesuffix("’s")


def _is_topic_word(word: str) -> bool:
    return _bare(word) in _TOPIC_WORDS or word.strip(".,;:").upper() in _TOPIC_ACRONYMS


def _is_acronym(word: str) -> bool:
    w = word.strip(".,;:")
    return (
        bool(re.fullmatch(r"[A-Z][A-Z0-9\-]{1,7}", w))
        and w.upper() not in _TOPIC_ACRONYMS
    )


_CONNECTORS = {"of", "for", "the", "on", "in", "at", "de", "du", "der", "und", "-", "–"}


def _side_kind(side: str, all_caps_name: bool = False) -> str:
    """Classify one side of a conjunction.

    Returns "actor" (a complete actor name on its own), "bare" (a short
    proper name with no head noun, e.g. "Johnson", "Alice", "Ernst"),
    "topic" (a subject area, e.g. "Technology", "Climate Action") or
    "fragment" (anything else, e.g. "Royal Institute and" + "Observatory").
    """
    s = re.sub(r"^(the)\s+", "", side.strip(" ,;:-–|"), flags=re.I)
    words = _words(s)
    if not words:
        return "fragment"
    lowered = s.lower().strip(".")
    if lowered in _COUNTRY_NAMES or lowered in _KNOWN_ACTOR_NAMES:
        return "actor"
    content = [w for w in words if _bare(w) not in _CONNECTORS]
    if content and all(_is_topic_word(w) for w in content):
        return "topic"
    if _JURISDICTION_RE.match(s):
        return "actor"
    # In an all-caps name ("ALICE & BOB") capitals say nothing.
    if len(words) == 1 and _is_acronym(words[0]) and not all_caps_name:
        return "actor"
    has_head = any(_bare(w) in _ORG_HEAD_WORDS for w in words)
    # A headed side needs a proper qualifier to stand alone: "University of
    # Oxford" yes, "Public Administration" / "Television Centre" no.
    proper = [
        w for w in content
        if re.match(r"[A-Z]", w)
        and _bare(w) not in _ORG_HEAD_WORDS
        and not _is_topic_word(w)
    ]
    if has_head and proper:
        return "actor"
    if (
        len(words) <= 3
        and not has_head
        and all(re.match(r"[A-Z]", w) for w in words)
        and not any(_is_topic_word(w) for w in words)
    ):
        return "bare"
    return "fragment"


def _abbreviation_covers_both_sides(entity: str, core: str) -> bool:
    """'UK Research and Innovation (UKRI)': the trailing abbreviation starts
    with an initial from the left side and contains an initial from the right
    side, so the name was one organisation all along."""
    m = re.search(r"\(([^()]+)\)\s*$", entity.strip())
    if not m:
        return False
    letters = re.sub(r"[^A-Z]", "", m.group(1))
    if len(letters) < 3:
        return False
    conj = _CONJ_RE.search(core)
    if not conj:
        return False
    left, right = core[:conj.start()], core[conj.end():]
    init_l = {w[0].upper() for w in _words(left) if w[:1].isalpha()}
    init_r = {w[0].upper() for w in _words(right) if w[:1].isalpha()}
    return letters[0] in init_l and any(ch in init_r for ch in letters[1:])


def composite_analysis(entity: str, category: str = "") -> tuple[str, str]:
    """Return (decision, reason). See the module comment above COMPOSITE_PATTERNS."""
    raw = re.sub(r"\*+", "", str(entity or "")).strip()
    category = str(category or "").lower().strip()

    for pattern in COMPOSITE_PATTERNS:
        if re.search(pattern, raw, flags=re.I):
            return "pair", "collaboration_phrase"

    core = _strip_parentheticals(raw)
    if not _CONJ_RE.search(core):
        return "single", "no_conjunction"

    unprefixed = re.sub(r"^the\s+", "", core, flags=re.I)
    if unprefixed[:1].islower():
        return "generic", "lowercase_generic_phrase"

    if _GENERIC_AFTER_CONJ_RE.search(" " + core):
        return "generic", "and_other"

    # "Federal Departments and Agencies", "Tribal Colleges and Universities":
    # a class of actors. Not when a singular head names one body ("Ministry
    # of Science, Innovation and Universities") or the name is long.
    core_words = _words(core)
    if (
        _bare(core_words[-1]) in _GENERIC_PLURAL_END
        and not any(_bare(w) in _ORG_HEAD_WORDS for w in core_words)
        and (len(core_words) <= 6 or core_words[-1][:1].islower())
    ):
        return "generic", "generic_plural"

    if re.sub(r"^the\s+", "", core.lower()) in _KNOWN_SINGLE_NAMES or core.lower() in _KNOWN_SINGLE_NAMES:
        return "single", "known_single_name"
    all_caps_name = core.upper() == core

    conjs = list(_CONJ_RE.finditer(core))

    # Either side entirely lowercase: "Enterprise and government",
    # "Clinical and mental health experts".
    for c in conjs:
        left, right = core[:c.start()], core[c.end():]
        for side in (left, right):
            side_words = [w for w in _words(side) if re.search(r"[A-Za-z]", w)]
            if side_words and all(w[:1].islower() for w in side_words):
                return "generic", "lowercase_side"

    # "President and CEO", "Founder & CEO": one person's compound title.
    def title_adjacent(c: re.Match) -> bool:
        before = _words(core[:c.start()])
        after = _words(core[c.end():])
        return bool(before and after
                    and _bare(before[-1]) in _TITLE_WORDS
                    and _bare(after[0]) in _TITLE_WORDS)

    if all(title_adjacent(c) for c in conjs):
        return "single", "compound_job_title"

    if _abbreviation_covers_both_sides(raw, core):
        return "single", "abbreviation_covers_both_sides"

    words = _words(core)
    has_head = any(_bare(w) in _ORG_HEAD_WORDS for w in words)
    ends_with_country = any(
        core.lower().rstrip(". ").endswith(" " + c) for c in _COUNTRY_NAMES
    )

    # Comma lists without any organisation head noun: author lists
    # ("Robert Phaal, Clare Farrukh and David Probert") or several people.
    if "," in core and not has_head and not ends_with_country:
        items = [
            i.strip() for i in re.split(r",|\s+(?:and|&)\s+", core) if i.strip()
        ]
        topical = sum(
            1 for i in items if any(_is_topic_word(w) for w in _words(i))
        )
        if len(items) >= 3 and topical * 2 < len(items):
            return "pair", "name_list"

    # Whole name is a subject area: "Quantum Science and Technology",
    # "Media & Entertainment".
    content = [w for w in words if _bare(w) not in _CONNECTORS | {"and", "&"}]
    if content and not has_head and all(_is_topic_word(w) for w in content):
        return "generic", "topic_phrase"

    ambiguous = False
    for c in conjs:
        if title_adjacent(c):
            continue
        conj_word = c.group(1).lower()
        left, right = core[:c.start()], core[c.end():]
        # Only the segment touching the conjunction matters:
        # "Center for Applied Mathematics and Theoretical Physics, University
        # of Maribor" -> right side is "Theoretical Physics".
        left_local = re.split(r",|\s[-–|]\s", left)[-1]
        right_local = re.split(r",|\s[-–|]\s|\s(?:of the|at)\s", right)[0]
        lk = _side_kind(left_local, all_caps_name)
        rk = _side_kind(right_local, all_caps_name)
        right_words = _words(right_local)
        if conj_word == "&" and right_words and _bare(right_words[0]) in _FIRM_SUFFIX_WORDS:
            continue  # "Mitsui & Co. Ltd.", "Rigetti & Co, Inc."
        whole_is_two_names = left_local.strip() == left.strip() and right_local.strip() == right.strip()

        if lk == "actor" and rk == "actor":
            return "pair", "two_complete_names"

        no_head_either_side = not any(
            _bare(w) in _ORG_HEAD_WORDS for w in _words(left_local) + _words(right_local)
        )
        if whole_is_two_names and no_head_either_side and {lk, rk} <= {"actor", "bare"}:
            l_norm, r_norm = _bare(left_local), _bare(right_local)
            if l_norm == r_norm:  # "Johnson and Johnson", "Saatchi & Saatchi"
                continue
            r_first = _words(right_local)[0]
            if _bare(r_first) in _FIRM_SUFFIX_WORDS:  # "Bain & Company"
                continue
            short_letters = all(
                re.fullmatch(r"[A-Z]{1,2}", s.strip()) for s in (left_local, right_local)
            )
            if short_letters:  # "AT & T"
                continue
            person_category = category in {
                "individual", "entrepreneurial scientist", "innovation organizer",
            }
            if conj_word == "&" and lk == "bare" and rk == "bare" and not person_category:
                # "Ernst & Young", "Alice & Bob", "Frost & Sullivan": the
                # classic firm-name form.
                continue
            return "pair", "two_short_names"

        if right_local.strip().lower().startswith("the ") and rk == "actor" and lk in {"actor", "bare"}:
            return "pair", "and_the_named_actor"

        if {lk, rk} == {"actor", "bare"}:
            ambiguous = True

    if ambiguous:
        return "ambiguous", "complete_name_and_bare_name"
    return "single", "conjunction_inside_name"


def is_composite_actor(entity: str, category: str = "") -> bool:
    """True if the name is a concatenation of actors or a generic phrase."""
    return composite_analysis(entity, category)[0] in {"pair", "generic"}

def is_generic_fragment(entity: str) -> bool:
    return normalize_text(entity) in GENERIC_FRAGMENT_KEYS

def is_actor_node(record: dict) -> bool:
    status = normalize_status(record)
    category = normalize_category(record).lower().strip()
    entity_raw = str(record.get("entity", "")).strip()
    entity = normalize_text(entity_raw)

    if not entity:
        return False

    if status != "entity":
        return False

    if category in {"", "null", "unknown"}:
        return False

    if entity in GENERIC_FRAGMENT_KEYS:
        return False

    if is_generic_class_name(entity_raw):
        return False

    if is_composite_actor(entity_raw, category):
        return False

    if entity in {"other institutions", "scientists at baqis"}:
        return False

    PRODUCT_OR_PLATFORM_NAMES = {
        "zuchongzhi cloud",
        "tianyan quantum cloud",
        "origin quantum cloud",
        "origin wukong",
        "zuchongzhi 3 0",
        "zuchongzhi 3 2",
        "tianyan 504",
    }

    if entity in PRODUCT_OR_PLATFORM_NAMES:
        return False

    if "platform" in entity and not re.search(r"\b(company|group|institute|university|center|centre)\b", entity):
        return False

    return True

def entity_similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, normalize_text(a), normalize_text(b)).ratio()


def alias_match_key(value: str) -> str:
    """Key used to decide that two aliases name the same actor.

    normalize_text() keeps only a-z/0-9, so every alias written in another
    script ("日本", "대한민국", "افغانستان") becomes the empty string. Comparing
    those empty keys made every country in a country drop-down share an alias,
    and "Japan (日本)" swallowed "South Korea (대한민국)" and "Afghanistan
    (افغانستان)". Such aliases are compared on their own (case-folded) text
    instead; an alias that is still empty never matches anything.
    """
    key = normalize_text(value)
    if key:
        return key
    text = "".join(
        ch for ch in str(value or "") if unicodedata.category(ch)[0] not in {"C", "Z", "P", "S"}
    )
    return text.casefold()


def should_merge(name_a: str, name_b: str, aliases_a: set[str], aliases_b: set[str]) -> bool:
    keys_a = {alias_match_key(x) for x in aliases_a} - {""}
    keys_b = {alias_match_key(x) for x in aliases_b} - {""}

    if keys_a & keys_b:
        return True

    a = normalize_text(name_a)
    b = normalize_text(name_b)

    if not a or not b:
        return False

    # Merge obvious suffix variants.
    suffixes = [
        " co",
        " co ltd",
        " company",
        " technology",
    ]

    for suffix in suffixes:
        if a == b + suffix or b == a + suffix:
            return True

    # Merge abbreviation only if abbreviation is listed as alias.
    if len(a) <= 6 and a in keys_b:
        return True

    if len(b) <= 6 and b in keys_a:
        return True

    # Conservative fuzzy merge for long nearly identical names.
    if len(a) > 12 and len(b) > 12 and entity_similarity(a, b) > 0.93:
        return True

    return False


def choose_best_record(records: list[dict]) -> dict:
    def score(r: dict) -> tuple:
        category = normalize_category(r)
        sentence = str(r.get("occurrence_sentence", ""))
        confidence = str(r.get("confidence", "")).lower()

        confidence_score = {"high": 3, "medium": 2, "low": 1}.get(confidence, 0)

        return (
            CATEGORY_PRIORITY.get(category, 0),
            confidence_score,
            len(sentence),
        )

    return max(records, key=score)

def review_flags(record: dict) -> tuple[bool, str]:
    entity = str(record.get("entity", "")).strip()
    key = normalize_text(entity)

    if composite_analysis(entity, record.get("category", ""))[0] == "ambiguous":
        return True, "possible_composite_actor"

    if key in {"center", "centre", "institute", "university"}:
        return True, "generic_fragment"

    if str(record.get("occurrence_sentence", "")).strip().endswith(";"):
        return True, "list_fragment_context"

    return False, ""

def merge_group(records: list[dict]) -> dict:
    best = choose_best_record(records).copy()

    all_aliases = set()
    all_pages = set()
    all_mentions = []

    for r in records:
        entity = display_clean(r.get("entity", ""))
        all_aliases.update(extract_aliases(entity))

        page = r.get("page")
        if page is not None:
            all_pages.add(page)

        all_mentions.append({
            "entity": entity,
            "page": page,
            "role_in_text": r.get("role_in_text", ""),
            "occurrence_sentence": r.get("occurrence_sentence", ""),
            "source_document": r.get("source_document", ""),
        })

    best["entity"] = display_clean(best.get("entity", ""))
    best["status"] = "entity"
    best["category"] = normalize_category(best)
    best["canonical_actor_key"] = normalize_text(best["entity"])
    best["aliases"] = sorted(all_aliases)
    best["pages"] = sorted(all_pages)
    best["mentions"] = all_mentions

    needs_review, review_reason = review_flags(best)
    best["needs_review"] = needs_review
    best["review_reason"] = review_reason

    return best


def canonicalize(records: list[dict]) -> list[dict]:
    candidate_records = []

    for r in records:
        if not isinstance(r, dict):
            continue

        r = r.copy()
        r["status"] = normalize_status(r)
        r["category"] = normalize_category(r)

        if is_actor_node(r):
            candidate_records.append(r)

    groups: list[list[dict]] = []

    for record in candidate_records:
        entity = display_clean(record.get("entity", ""))
        aliases = set(extract_aliases(entity))

        matched_group = None

        for group in groups:
            group_aliases = set()
            group_names = []

            for existing in group:
                existing_name = display_clean(existing.get("entity", ""))
                group_names.append(existing_name)
                group_aliases.update(extract_aliases(existing_name))

            if any(should_merge(entity, group_name, aliases, group_aliases) for group_name in group_names):
                matched_group = group
                break

        if matched_group is None:
            groups.append([record])
        else:
            matched_group.append(record)

    nodes = [merge_group(group) for group in groups]
    nodes.sort(key=lambda x: normalize_text(x.get("entity", "")))

    return nodes


def main():
    records = json.loads(INPUT_JSON.read_text(encoding="utf-8"))
    nodes = canonicalize(records)

    OUTPUT_JSON.write_text(
        json.dumps(nodes, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print(f"Loaded {len(records)} extracted records")
    print(f"Saved {OUTPUT_JSON} with {len(nodes)} canonical actor nodes")


if __name__ == "__main__":
    main()