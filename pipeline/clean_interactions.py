import importlib.util
import json
import re
from pathlib import Path


def _load_sibling(name: str):
    """Import pipeline/<name>.py from this file's own folder.

    Loaded by path (not `import name`) so that tools/replay_clean.py, which
    loads an old revision of these stages from a scratch folder, pairs this
    file with the clean_actors.py of the same revision.
    """
    path = Path(__file__).resolve().with_name(f"{name}.py")
    # Not registered in sys.modules, so the name does not need to be unique.
    spec = importlib.util.spec_from_file_location(f"_sibling_{name}", path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


# Generic class names ("startups", "member states", "the office") are
# defined once, in clean_actors.py; edges to them are dropped here.
is_generic_class_name = _load_sibling("clean_actors").is_generic_class_name

INPUT_JSON = Path("3_interaction_results.json")
OUTPUT_JSON = Path("4_edges.json")
ACTOR_NODES_JSON = Path("2_actor_nodes.json")   # optional: aliases for the name check

ALLOWED_RELATION_LABELS = {
    "technology_transfer",
    "collaborative_leadership",
    "substitution",
    "networking",
    "collaboration_conflict_moderation",
    "no_explicit_relation",
}

REQUIRED_FIELDS = {
    "source_actor",
    "target_actor",
    "interaction_phrase",
    "occurrence_sentence",
    "source_document",
    "page",
}

OPTIONAL_DEFAULTS = {
    "relation_label": "no_explicit_relation",
    "relation_label_confidence": "low",
}

DROP_TEXT_PATTERNS = [
    r"\bby\s+[A-Z][A-Za-z\-]+\s+[A-Z][A-Za-z\-]+\s+and\s+[A-Z][A-Za-z\-]+\s+[A-Z][A-Za-z\-]+\b",
    r"\|\s*\d+\b",
    r"\bthe author would like to thank\b",
    r"\bthis report is produced by\b",
    r"\ball rights reserved\b",
    r"\bviews, positions, and conclusions\b",
    r"\bis a fellow with\b",
    r"\bis a senior adviser\b",
    r"\bis a senior advisor\b",
    r"\bformer intern\b",
    r"\b©\b",
]

BAD_PHRASE_PATTERNS = [
    r"^and$",
    r"^or$",
    r"^;+$",
    r"^[,.;:\-–—]+$",
    r"^including$",
    r"^such as$",
    r"\bstands out for\b",
    r"\bfocuses of the fund\b",
    r"\bmentioned establishment\b",
]

VAGUE_GROUP_PATTERNS = [
    r"\busers\b",
    r"\bstakeholders\b",
    r"\bresearchers\b",
    r"\bscientists\b",
    r"\bsuppliers\b",
    r"\bcompanies\b",
    r"\binstitutions\b",
    r"\bother institutions\b",
]

# Group nouns / pronouns that make an ENDPOINT vague ("researchers", "UK
# companies", "Start-ups", "Hochschulen", "We"). Applied to the source/target
# actor names only, not to the whole sentence. Matched on a unicode-aware,
# hyphen-joined key (see _vague_key), so "Start-ups" -> "startups" and
# "Universitäten" keeps its umlaut.
VAGUE_ENDPOINT_HEADS = {
    # English
    "users", "stakeholders", "researchers", "scientists", "suppliers",
    "companies", "institutions", "startups", "universities", "firms",
    "partners", "investors", "governments", "agencies", "ministries",
    "smes", "sme", "businesses", "enterprises", "industries", "industry",
    "academia", "organisations", "organizations", "entrepreneurs", "founders",
    "developers", "customers", "experts", "members", "countries", "nations",
    # German
    "unternehmen", "hochschulen", "universitäten", "forschungseinrichtungen",
    "einrichtungen", "kmu", "firmen", "akteure", "forschende", "forscher",
    "wissenschaftler", "nutzer", "anwender", "gründer", "partner",
    "institutionen", "behörden", "ministerien", "länder", "betriebe",
}
# Heads that also end real organisation names ("EQT Partners", "United
# Nations", "Accenture Industries"): vague only when every other word of the
# name is lower-case ("industry partners", "our members") or absent.
NAME_LIKE_HEADS = {
    "partners", "partner", "industries", "industry", "enterprises", "founders",
    "investors", "developers", "members", "nations", "businesses",
    "organisations", "organizations", "experts", "customers",
}
# Pronouns copied as actors ("We will promote ...").
VAGUE_ENDPOINT_EXACT = {"we", "us", "our", "they", "it", "you", "wir", "sie", "uns"}

# Legal-form suffixes stripped before comparing the two endpoints (class 3:
# "Intel" vs "Intel Corporation" is a self-relation).
LEGAL_SUFFIXES = {
    "inc", "incorporated", "corp", "corporation", "ltd", "limited", "llc", "llp",
    "plc", "gmbh", "ag", "se", "sa", "sas", "sarl", "bv", "nv", "oy", "oyj", "ab",
    "as", "aps", "spa", "srl", "pty", "kk", "co", "company", "holdings", "holding",
    "group", "the",
}
# Generic descriptor tails that make a short alias of the same organisation,
# not a separate unit ("Horizon Quantum" ~ "Horizon", "QuantERA network" ~
# "QuantERA"). Deliberately excludes labs/research/foundry/ventures, which
# name real sub-units.
SAME_ENTITY_TAILS = {"quantum", "network", "computing", "technologies", "technology", "tech", "ai"}

# Country-like endpoints (classes 1 and 2). An actor also counts when its
# category in 2_actor_nodes.json is "country".
COUNTRY_NAMES = {
    "us", "u s", "usa", "u s a", "united states", "united states of america", "america",
    "uk", "u k", "united kingdom", "great britain", "britain", "england", "scotland", "wales",
    "eu", "european union", "europe", "china", "prc", "people s republic of china", "japan",
    "korea", "south korea", "republic of korea", "north korea", "india", "germany", "deutschland",
    "federal republic of germany", "france", "italy", "spain", "portugal", "netherlands",
    "the netherlands", "belgium", "luxembourg", "austria", "switzerland", "denmark",
    "kingdom of denmark", "sweden", "norway", "finland", "iceland", "ireland", "poland",
    "czech republic", "czechia", "slovakia", "slovenia", "hungary", "romania", "bulgaria",
    "greece", "croatia", "estonia", "latvia", "lithuania", "russia", "russian federation",
    "ukraine", "turkey", "türkiye", "republic of türkiye", "israel", "saudi arabia",
    "united arab emirates", "uae", "qatar", "egypt", "south africa", "nigeria", "kenya",
    "canada", "mexico", "brazil", "argentina", "chile", "australia", "new zealand",
    "singapore", "taiwan", "hong kong", "malaysia", "thailand", "vietnam", "indonesia",
    "philippines", "pakistan", "iran", "bavaria", "bayern",
}

# Class 1: comparison / ranking language between two countries.
COMPARISON_RE = re.compile(
    r"\b(?:more|less|fewer|greater|larger|smaller|higher|lower|faster|bigger)\s+than\b"
    r"|\btimes (?:more|less|as much|as many|larger|higher)\b"
    r"|\bcompared (?:to|with)\b|\bin comparison (?:to|with)\b|\bahead of\b|\bbehind\b"
    r"|\boutpac\w*|\bovertak\w*|\btrail(?:s|ed|ing)?\b|\bran(?:k|ks|ked|king|kings)\b"
    r"|\b(?:countries|nations|leaders|players) (?:like|such as|including)\b"
    r"|\bcompetit\w*|\bcompet(?:e|es|ed|ing)\b|\brival\w*|\b(?:arms |tech |quantum )?race\b"
    r"|\bvs\.?(?=\s)|\bversus\b|\blike the (?:us|u\.s\.|uk|eu)\b",
    re.I,
)

# An explicit money flow between the two countries ("EU funding directed to
# Finland", "funding from countries like the US, Japan ...") outweighs the
# comparison wording around it.
FUNDING_FLOW_RE = re.compile(
    r"\b(?:funding|funds|investments?|grants?)\s+(?:\w+\s+){0,3}?(?:from|to|directed to|for)\b|\bfunded by\b",
    re.I,
)

# Class 2: a country that only appears as a beneficiary / possessive.
BENEFICIARY_VERB_RE = re.compile(
    r"\b(?:advanc|strengthen|bolster|boost|secur|accelerat|grow|promot|enhanc|protect|position)\w*"
    r"(?:\s+(?:the|its|their|our))?\s*$",
    re.I,
)
RELATIONAL_NOUN_AFTER_POSSESSIVE_RE = re.compile(
    r"^\s*(?:[\w-]+\s+){0,5}?(?:funding|funds?|support|investments?|commitment|spending|partnership|"
    r"collaboration|cooperation|agreement|contract|grants?|alliance|membership|programme|program|"
    r"initiative|mission|ministry|government|agency)\b",
    re.I,
)

# Class 5: media outlets covering an actor (logo walls, "featured in").
MEDIA_NAMES = {
    "forbes", "reuters", "bloomberg", "cnbc", "techcrunch", "wired", "financial times", "ft",
    "wall street journal", "the wall street journal", "wsj", "new york times", "the new york times",
    "nyt", "bbc", "cnn", "the economist", "economist", "nature electronics", "physics world",
    "ieee spectrum", "aerospace america", "schwab network", "nextgov", "venturebeat", "zdnet",
    "the verge", "axios", "politico", "hpcwire", "the quantum insider", "quantum insider", "tqi",
    "the quantum daily", "inside quantum technology", "fortune", "business insider", "yahoo finance",
    "fast company", "mit technology review", "scientific american", "new scientist",
}
MEDIA_CATEGORIES = {"media and cultural institutions"}
COVERAGE_RE = re.compile(
    r"\bfeatur(?:e|es|ed|ing)\b|\barticles?\b|\binterview\w*|\bpodcast\w*|\bepisode\b|\bcoverage\b"
    r"|\bcovered\b|\bstory\b|\breported\b|\bas seen (?:in|on)\b|\bpublished in\b|\bcolumn\b"
    r"|\bwrites?\b|\bwrote\b|\blogo\b|!\[",
    re.I,
)

# Class 6: speaker line-ups. A sentence that only lists people ("Meet these
# 6: Steve Yalovitser (Amazon Web Services); Joseph Wolfe (DLA Piper); ...",
# "with confirmed talks from Michel Devoret (Yale University), Peter Zoller
# (...), ...") is not a relation between the listed people. Only person ->
# person edges are dropped, and only when the sentence names a speaking
# context and says nothing about the people acting together. The person ->
# own organisation edge from the same list item is kept. Organisations
# listed as sponsors / attendees / panel members are left alone: in the data
# such lists mix real partner relations ("our partners at NVIDIA", "co-led
# hackathon") with plain co-listing, so no safe rule exists for them.
PERSON_CATEGORIES = {"individual", "entrepreneurial scientist", "innovation organizer"}
SPEAKER_CONTEXT_RE = re.compile(
    r"\bspeak(?:er|ers|ing)\b|\btalks? (?:from|by)\b|\bpanel(?:s|ist|ists)?\b|\bkeynotes?\b"
    r"|\bpresenters?\b|\bmeet these\b|\bline-?up\b",
    re.I,
)
JOINT_ACTION_RE = re.compile(
    r"\btogether\b|\bjointly\b|\bcollaborat\w*|\bco-?(?:author|found|develop|lead|led|organi[sz])\w*",
    re.I,
)
LIST_SEPARATOR_RE = re.compile(r";|,|\|\s|\band\b|&")

# Evidence that a sentence describes an actual relation. Matched
# case-insensitively against interaction_phrase + occurrence_sentence.
# Stems/inflections are spelled out so "supported", "funding", "invests"
# etc. count, not only the exact English forms. Words that are also common
# parts of organisation names are restricted to their verb forms
# (e.g. "commissioned", never "Commission"; "founded", never "found").
ANNOUNCED_PATTERN = r"\bannounced\b"
# Two or more "announc*" tokens in one sentence = a list/comparison of separate
# announcements; "announced" is then not evidence of a relation.
ANNOUNCE_TOKEN_RE = re.compile(r"\bannounc\w*", re.I)

EVIDENCE_PATTERNS = {
    "technology_transfer": [
        r"\bsp(?:un|in)[- ]?(?:off|out)s?\b",          # spun off, spin-off, spinout
        r"\bcommerciali[sz]",
        r"\bdeploy(?:s|ed|ing|ment|ments)?\b",
        r"\bdevelop(?:s|ed|ing)?\b",
        r"\bdeveloped by\b",
        r"\bmanufactur",
        r"\bproduc(?:e|es|ed)\b",
        r"\bmass produc",
        r"\bdonat",
        r"\bequipment\b",
        r"\btechnology transfer\b",
        r"\blicen[cs](?:e|es|ed|ing|or|ee)\b",
        r"\bpatent(?:s|ed|ing)?\b",
        r"\binfrastructure\b",
        r"\bcommercial deployment\b",
        r"\bdeliver(?:s|ed|ing)? to\b",
        r"\bexport(?:s|ed|ing)? to\b",
        r"\bsuppl(?:ies|ied|ier of|ier to)\b",
        r"\bcloud platform\b",
        r"\bapplication development\b",
        r"\bmarket-ready\b",
    ],
    "collaborative_leadership": [
        r"\bestablish(?:es|ed|ing|ment)?\b",
        r"\b(?:co-?)?found(?:ed|ing|ers?)\b",          # founded/co-founded/founder; not "found"
        r"\blaunch(?:es|ed|ing)?\b",
        r"\bfund(?:s|ed|ing|er|ers)?\b",
        r"\bfinanc(?:e|es|ed|ing)\b",
        r"\bcreat(?:e|es|ed|ing)\b",
        r"\bset(?:s|ting)? up\b",
        r"\bformed\b",
        r"\bcoordinat",
        r"\bconven",
        r"\borganis",
        r"\borganiz",
        r"\bguided\b",
        r"\bled by\b",
        # ANNOUNCED_PATTERN is ignored in comparison sentences, see
        # has_real_evidence() ("Google announced X ..., IonQ announced Y ...,
        # Japan targets Z" is not a relation between Google and Japan).
        ANNOUNCED_PATTERN,
        r"\bappoint(?:s|ed|ing|ment|ments)\b",
        r"\bcontract(?:s|ed)?\b",
        r"\bawards?(?:ed)?\b",
        r"\bselect(?:ed|ion) by\b",
        r"\bsigned investment intent agreements\b",
        r"\bprovided risk capital\b",
        r"\bsupport(?:s|ed|ing)?\b",
        r"\bprioriti[sz](?:e|es|ed|ing)\b",
        r"\bopen to\b",            # grant calls open to {actor}: institutional access relationship
        r"\bgrant call",           # thematic/funding calls
        r"\bthematic call",
        r"\bhosted by\b",          # X hosted by Y: institutional hosting relationship
        r"\bhost(?:s|ed|ing)?\b",
        r"\bheadquarter(?:s|ed)?\b",
        r"\boversee(?:s|n|ing)?\b",
        r"\boversaw\b",
        r"\brepresent(?:s|ed|ing)?\b",
        r"\bcommission(?:ed|ing)\b",                   # verb only: never "European Commission"
        r"\bback(?:s|ed|ing)\b",
        r"\binvest(?:s|ed|ing|ment|ments|or|ors)?\b",
        r"\bsponsor(?:s|ed|ing|ship)?\b",
    ],
    "networking": [
        r"\bin collaboration with\b",
        r"\bcollaborat(?:e|es|ed|ing|ion|ions|ive|or|ors)\b",
        r"\bin cooperation with\b",
        r"\bco-?operat(?:e|es|ed|ing|ion|ions|ive)\b",
        r"\bjoint(?:ly)?\b",
        r"\bpartner",
        r"\bnetwork\b",
        r"\bconsorti(?:um|a)\b",
        r"\balliance\b",
        r"\baffiliat(?:e|es|ed|ion)\b",
        r"\bmembers? of\b",
        r"\bmembership\b",
        r"\bparticipat",
        r"\bcontrolling shareholder\b",
        r"\bshareholders?\b",
        r"\bowned by\b",
        r"\bown(?:s|ed)\b",
        r"\bacqui(?:re|res|red|ring|sition|sitions)\b",
        r"\bmerg(?:e|ed|er|ers|ing)\b",
        r"\bbusiness combination\b",
        r"\bintegrat(?:e|es|ed|ing) into\b",
        r"\bjoin(?:s|ed|ing)\b",
        r"\bjointly announced\b",
        r"\btogether\b",
        r"\bteam(?:s|ed|ing)? up\b",
        r"\bwork(?:s|ed|ing)? (?:closely )?with\b",
        r"\bagreements?\b",
        r"\bmou\b",
        r"\bmemorand(?:um|a) of understanding\b",
        r"\bco-?(?:develop|build|built|creat|design|host|organi[sz]|fund|lead|led)\w*",
    ],
    "substitution": [
        r"\bsubstitut",
        r"\breplac(?:e|es|ed|ing)\b",
        r"\bfills? the gap\b",
        r"\bstepped in\b",
        r"\btook over\b",
    ],
    "collaboration_conflict_moderation": [
        r"\bmediat(?:e|es|ed|ing|ion)\b",
        r"\bmoderate\b",
        r"\bresolved? tensions\b",
        r"\balign(ed|ing)? interests\b",
        r"\bconflict\b",
        r"\bwin-win\b",
    ],
}

# German evidence (Bavaria.pdf etc.), mapped to the same relation labels.
# Separable verbs ("arbeitet ... zusammen") are matched loosely within a clause.
GERMAN_EVIDENCE_PATTERNS = {
    "technology_transfer": [
        r"\bausgründung\w*",
        r"\bausgegründet\b",
        r"\btechnologietransfer\w*",
        r"\bwissenstransfer\w*",
        r"\blizen[sz]\w*",
        r"\b(?:mit|weiter)?entwickel(?:t|n|te|ten)\b",
        r"\bkommerziali[sz]i\w*",
    ],
    "collaborative_leadership": [
        r"\b(?:ge)?förder(?:t|n|te|ten|ung|ungen|er|programm\w*)?\b",
        r"\bfinanzier\w*",
        r"\b(?:mit)?gegründet\b",
        r"\bgründete[nt]?\b",
        r"\bgründer\w*",
        r"\bgründung\w*",
        r"\bmitbegründ\w*",
        r"\bim auftrag\b",
        r"\bbeauftrag\w*",
        r"\bunterstütz\w*",
        r"\binitiiert\w*",
        r"\bins leben gerufen\b",
        r"\b(?:ein|er)gerichtet\b",
        r"\bkoordinier\w*",
        r"\bkoordination\w*",
        r"\bgeleitet\b",
        r"\bunter (?:der )?leitung\b",
        r"\binvestier\w*",
        r"\binvestition\w*",
    ],
    "networking": [
        r"\bkooperier\w*",
        r"\bkooperation\w*",
        r"\bzusammenarbeit\w*",
        r"\barbeite[nt]?\b[^.;]{0,80}\bzusammen\b",
        r"\bgemeinsam\w*",
        r"\bbeteilig\w*",
        r"\bmitglied\w*",
        r"\bverbund\w*",
        r"\bnetzwerk\w*",
        r"\bkonsorti\w*",
        r"\ballianz\w*",
        r"\bbündnis\w*",
        r"\bübernahme\b",
        r"\bübernommen\b",
        r"\bpartnerschaft\w*",
    ],
}

for _label, _patterns in GERMAN_EVIDENCE_PATTERNS.items():
    EVIDENCE_PATTERNS[_label] = EVIDENCE_PATTERNS[_label] + _patterns

_COMPILED: dict[str, re.Pattern] = {}


def _compiled(pattern: str) -> re.Pattern:
    rx = _COMPILED.get(pattern)
    if rx is None:
        rx = _COMPILED[pattern] = re.compile(pattern, flags=re.I)
    return rx


LOW_VALUE_SPEECH_ONLY = [
    r"\bsaid\b",
    r"\bstated\b",
    r"\bhas stated\b",
    r"\bnoted\b",
    r"\bmentioned\b",
    r"\baccording to\b",
    r"\breaffirmed\b",
]


def normalize_text(text: str) -> str:
    text = str(text or "").strip()
    text = re.sub(r"\s+", " ", text)
    return text


def normalize_name(name: str) -> str:
    name = normalize_text(name).lower()
    name = re.sub(r"\([^)]*\)", "", name)
    name = re.sub(r"\b(the|a|an)\b", " ", name)
    name = re.sub(r"[^a-z0-9\s]", " ", name)
    name = re.sub(r"\s+", " ", name)
    return name.strip()


def normalize_for_sentence_match(text: str) -> str:
    """Like normalize_name but keeps parenthetical content.

    Sentences often introduce entities as "Full Name (ABBR)". When checking
    whether a canonical actor name appears in a sentence, we need both the
    full form and the abbreviation to remain searchable. normalize_name strips
    parentheticals (correct for canonical names), so we use this variant for
    sentences.
    """
    text = normalize_text(text).lower()
    # Replace parens with spaces so "X (Y)" -> "x y" -- preserving Y as a word.
    text = re.sub(r"[()]", " ", text)
    text = re.sub(r"\b(the|a|an)\b", " ", text)
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def combined_text(edge: dict) -> str:
    return normalize_text(
        f"{edge.get('interaction_phrase', '')} {edge.get('occurrence_sentence', '')}"
    )


def has_pattern(patterns: list[str], text: str) -> bool:
    return any(_compiled(p).search(text) for p in patterns)


def clean_edge_fields(edge: dict) -> dict:
    edge = dict(edge)

    for field in [
        "source_actor",
        "target_actor",
        "interaction_phrase",
        "occurrence_sentence",
        "source_document",
    ]:
        edge[field] = normalize_text(edge.get(field, ""))

    for field, default in OPTIONAL_DEFAULTS.items():
        edge[field] = normalize_text(edge.get(field, default)) or default

    try:
        edge["page"] = int(edge.get("page")) # type: ignore
    except Exception:
        edge["page"] = edge.get("page")

    edge["relation_label"] = edge["relation_label"].strip()
    edge["relation_label_confidence"] = edge["relation_label_confidence"].lower().strip()

    if "controlling shareholder" in edge["occurrence_sentence"].lower():
        edge["interaction_phrase"] = "becoming the controlling shareholder of " + edge["target_actor"]
        edge["relation_label"] = "networking"

    if edge["relation_label"] not in ALLOWED_RELATION_LABELS:
        edge["relation_label"] = "no_explicit_relation"

    if edge["relation_label_confidence"] not in {"high", "medium", "low"}:
        edge["relation_label_confidence"] = "low"

    return edge


def schema_ok(edge: dict) -> bool:
    if not REQUIRED_FIELDS.issubset(edge.keys()):
        return False

    for field in REQUIRED_FIELDS:
        if edge.get(field) in [None, ""]:
            return False

    return True


def actors_ok(edge: dict) -> bool:
    source = normalize_name(edge.get("source_actor", ""))
    target = normalize_name(edge.get("target_actor", ""))

    if not source or not target:
        return False

    if source == target:
        return False

    return True


def malformed_ok(edge: dict) -> bool:
    if any('"' in str(k) or str(k).endswith(".") for k in edge.keys()):
        return False

    phrase = normalize_text(edge.get("interaction_phrase", ""))
    sentence = normalize_text(edge.get("occurrence_sentence", ""))

    if len(sentence.split()) < 5:
        return False

    if len(phrase) < 2:
        return False

    if sentence.count("{") or sentence.count("}"):
        return False

    return True


def evidence_text(edge: dict) -> str:
    """combined_text with the two endpoint names blanked out.

    Evidence words that only occur INSIDE an actor's own name ("Resonance
    Alliance Inc.", "QuantERA network", "European Investment Fund") say
    nothing about a relation between the two actors.
    """
    text = combined_text(edge)
    forms: set[str] = set()
    for name in (edge.get("source_actor", ""), edge.get("target_actor", "")):
        name = normalize_text(name)
        forms.add(name)
        forms.add(re.sub(r"\s*\([^)]*\)\s*$", "", name).strip())
        abbr = _extract_abbreviation(name)
        if abbr:
            forms.add(abbr)
    for form in sorted((f for f in forms if len(f) >= 3), key=len, reverse=True):
        text = re.sub(re.escape(form), " ", text, flags=re.I)
    return text


def _usable_patterns(label: str, edge: dict) -> list[str]:
    patterns = EVIDENCE_PATTERNS[label]
    sentence = str(edge.get("occurrence_sentence", ""))
    if len(ANNOUNCE_TOKEN_RE.findall(sentence)) >= 2:
        patterns = [p for p in patterns if p != ANNOUNCED_PATTERN]
    return patterns


def has_real_evidence(edge: dict) -> bool:
    text = evidence_text(edge)

    return any(
        has_pattern(_usable_patterns(label, edge), text)
        for label in EVIDENCE_PATTERNS
    )

# DEPRECATED (I think? ;-;)
def build_short_aliases(actor_nodes):
    short_aliases = set()

    for actor in actor_nodes:
        for alias in actor.get("aliases", []):
            key = normalize_name(alias)
            if 2 <= len(key) <= 6 and key.isalnum():
                short_aliases.add(key)

    return short_aliases

def actor_matches(actor_name, sentence, short_aliases):
    actor_key = normalize_name(actor_name)

    if actor_key in short_aliases:
        return re.search(rf"\b{re.escape(actor_key)}\b", sentence) is not None

    tokens = [t for t in actor_key.split() if len(t) > 3]
    return any(re.search(rf"\b{re.escape(t)}\b", sentence) for t in tokens)

def actors_appear_in_sentence(edge: dict, alias_index: dict | None = None) -> bool:
    return relation_phrase_links_actors(edge, alias_index)

def _extract_abbreviation(actor: str) -> str:
    """If actor is in the form 'Full Name (ABBR)', return the ABBR. Else ''."""
    m = re.search(r"\(([^)]+)\)\s*$", actor.strip())
    if not m:
        return ""
    abbr = m.group(1).strip()
    # Heuristic: an abbreviation is short and mostly uppercase/digits/punctuation,
    # not a long descriptive phrase. Avoid matching "(part of foo)" as an alias.
    if len(abbr) > 12:
        return ""
    return abbr


def actor_in_sentence(actor: str, sentence: str) -> bool:
    # Also try matching by abbreviation if the actor name has one.
    raw_actor = actor
    abbr = _extract_abbreviation(raw_actor)

    actor = normalize_name(actor)

    if actor and _actor_token_match(actor, sentence):
        return True

    if abbr:
        # Match the abbreviation as-is (case-insensitive, word-boundary) against
        # the *raw* token soup in the normalized sentence.
        abbr_normalized = normalize_for_sentence_match(abbr)
        if abbr_normalized and re.search(rf"\b{re.escape(abbr_normalized)}\b", sentence):
            return True

    return False


def _actor_token_match(actor: str, sentence: str) -> bool:
    """The original matching logic, factored out so we can try multiple actor forms."""
    if not actor:
        return False

    if len(actor) <= 6:
        return re.search(rf"\b{re.escape(actor)}\b", sentence) is not None

    # For multi-word actors, require either full normalized name
    # or at least 2 meaningful tokens.
    if actor in sentence:
        return True

    tokens = [t for t in actor.split() if len(t) > 3]
    if len(tokens) <= 1:
        return any(re.search(rf"\b{re.escape(t)}\b", sentence) for t in tokens)

    matches = sum(
        1 for t in tokens
        if re.search(rf"\b{re.escape(t)}\b", sentence)
    )

    return matches >= 2

def build_alias_index(actor_nodes: list[dict]) -> dict[str, list[str]]:
    """normalize_name(any name/alias of an actor) -> all its names/aliases.

    Built from 2_actor_nodes.json, so an edge whose LLM-copied actor name is
    the canonical "Full Name (ABBR)" still links when the sentence only uses
    another known alias of it.
    """
    index: dict[str, list[str]] = {}
    for node in actor_nodes or []:
        if not isinstance(node, dict):
            continue
        names = [node.get("entity", "")] + list(node.get("aliases") or [])
        names = [str(n).strip() for n in names if str(n or "").strip()]
        if not names:
            continue
        keys = {normalize_name(n) for n in names}
        if node.get("canonical_actor_key"):
            keys.add(normalize_name(node["canonical_actor_key"]))
        for key in keys:
            if not key:
                continue
            bucket = index.setdefault(key, [])
            for n in names:
                if n not in bucket:
                    bucket.append(n)
    return index


def load_alias_index(path: Path = ACTOR_NODES_JSON) -> dict[str, list[str]]:
    if not path.exists():
        return {}
    try:
        return build_alias_index(json.loads(path.read_text(encoding="utf-8")))
    except Exception as e:
        print(f"Could not read {path} for actor aliases ({e}); using edge names only.")
        return {}


def load_category_index(path: Path = ACTOR_NODES_JSON) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        return build_category_index(json.loads(path.read_text(encoding="utf-8")))
    except Exception:
        return {}


def actor_or_alias_in_sentence(actor: str, sentence: str, alias_index: dict | None) -> bool:
    if actor_in_sentence(actor, sentence):
        return True
    for alias in (alias_index or {}).get(normalize_name(actor), []):
        if alias != actor and actor_in_sentence(alias, sentence):
            return True
    return False


def relation_phrase_links_actors(edge: dict, alias_index: dict | None = None) -> bool:
    sentence = normalize_for_sentence_match(edge.get("occurrence_sentence", ""))
    source = edge.get("source_actor", "")
    target = edge.get("target_actor", "")

    return (actor_or_alias_in_sentence(source, sentence, alias_index)
            and actor_or_alias_in_sentence(target, sentence, alias_index))


def _vague_key(name: str) -> str:
    key = normalize_text(name).lower()
    key = re.sub(r"\([^)]*\)", " ", key)
    key = re.sub(r"(\w)-(\w)", r"\1\2", key)          # start-ups -> startups
    key = re.sub(r"[^\w\s]", " ", key)
    return re.sub(r"\s+", " ", key).strip()


def is_vague_endpoint(name: str) -> bool:
    """True for group nouns / pronouns used as an actor ("researchers",
    "UK companies", "Start-ups", "Hochschulen", "We")."""
    key = _vague_key(name)
    if not key:
        return False
    if key in VAGUE_ENDPOINT_EXACT:
        return True
    if is_generic_class_name(name):
        return True
    tokens = key.split()
    if " of " in f" {key} " or " der " in f" {key} " or len(tokens) > 3:
        return False
    if tokens[-1] not in VAGUE_ENDPOINT_HEADS:
        return False
    if tokens[-1] in NAME_LIKE_HEADS and len(tokens) > 1:
        words = re.sub(r"\([^)]*\)", " ", normalize_text(name)).split()[:-1]
        return all(not w[:1].isupper() for w in words)
    return True


def _entity_core(name: str) -> list[str]:
    """normalize_name tokens without legal-form suffixes (and leading 'the')."""
    tokens = normalize_name(name).split()
    while tokens and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()
    while tokens and tokens[0] == "the":
        tokens.pop(0)
    return tokens


def is_self_relation(source: str, target: str) -> bool:
    """Same organisation under two names: equal after dropping parentheticals
    and legal suffixes ("Intel" / "Intel Corporation (Nasdaq: INTC)"), or one
    is the other plus a generic descriptor ("Horizon" / "Horizon Quantum")."""
    a, b = _entity_core(source), _entity_core(target)
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    if long_[: len(short)] == short:
        tail = long_[len(short):]
        if tail and all(t in SAME_ENTITY_TAILS or t in LEGAL_SUFFIXES for t in tail):
            return len(" ".join(short)) >= 3
    return False


def build_category_index(actor_nodes: list[dict]) -> dict[str, str]:
    """normalize_name(any name/alias) -> lower-case category, from 2_actor_nodes.json."""
    index: dict[str, str] = {}
    for node in actor_nodes or []:
        if not isinstance(node, dict):
            continue
        category = str(node.get("category", "")).strip().lower()
        for n in [node.get("entity", "")] + list(node.get("aliases") or []):
            key = normalize_name(n)
            if key and category:
                index.setdefault(key, category)
    return index


def _category(name: str, category_index: dict | None) -> str:
    return (category_index or {}).get(normalize_name(name), "")


def is_country_like(name: str, category_index: dict | None = None) -> bool:
    key = normalize_name(name)
    if key in COUNTRY_NAMES or normalize_name(re.sub(r"\([^)]*\)", "", name)) in COUNTRY_NAMES:
        return True
    return _category(name, category_index) == "country"


def is_media(name: str, category_index: dict | None = None) -> bool:
    return (normalize_name(name) in MEDIA_NAMES
            or _category(name, category_index) in MEDIA_CATEGORIES)


def is_person(name: str, category_index: dict | None = None) -> bool:
    return _category(name, category_index) in PERSON_CATEGORIES


def list_items(sentence: str) -> list[str]:
    """Split a sentence into enumeration items at ; , 'and' & -- but never
    inside parentheses, so "Peter Zoller (ICOQI, Innsbruck)" stays one item
    together with its affiliation."""
    masked = sentence
    prev = None
    while prev != masked:
        prev = masked
        masked = re.sub(r"\([^()]*\)", lambda m: "\0" * len(m.group(0)), masked)
    items, start = [], 0
    for m in LIST_SEPARATOR_RE.finditer(masked):
        items.append(sentence[start:m.start()])
        start = m.end()
    items.append(sentence[start:])
    return [i.strip() for i in items if re.search(r"[A-Z]", i)]


def _item_indices(name: str, items: list[str], alias_index: dict | None) -> set[int]:
    return {
        i for i, item in enumerate(items)
        if actor_or_alias_in_sentence(name, normalize_for_sentence_match(item), alias_index)
    }


def is_speaker_list_pair(edge: dict, alias_index: dict | None = None,
                         category_index: dict | None = None) -> bool:
    """True for a person -> person edge whose only evidence is that both
    people are listed in the same speaker line-up (class 6)."""
    source = edge.get("source_actor", "")
    target = edge.get("target_actor", "")
    if not (is_person(source, category_index) and is_person(target, category_index)):
        return False
    sentence = str(edge.get("occurrence_sentence", ""))
    if not SPEAKER_CONTEXT_RE.search(sentence) or JOINT_ACTION_RE.search(sentence):
        return False
    items = list_items(sentence)
    if len(items) < 3:
        return False
    src_items = _item_indices(source, items, alias_index)
    tgt_items = _item_indices(target, items, alias_index)
    return bool(src_items) and bool(tgt_items) and not (src_items & tgt_items)


def _name_forms(name: str, alias_index: dict | None) -> list[str]:
    forms = {normalize_text(name), re.sub(r"\s*\([^)]*\)\s*$", "", normalize_text(name)).strip()}
    abbr = _extract_abbreviation(name)
    if abbr:
        forms.add(abbr)
    for alias in (alias_index or {}).get(normalize_name(name), []):
        forms.add(normalize_text(alias))
    if normalize_name(name) in {"us", "u s", "usa", "united states", "united states of america", "america"}:
        forms.update({"U.S.", "US", "USA", "United States", "United States of America", "America"})
    return sorted((f for f in forms if len(f) >= 2), key=len, reverse=True)


def country_only_beneficiary(country: str, sentence: str, alias_index: dict | None = None,
                             partner: str | None = None) -> bool:
    """True if every mention of `country` in the sentence is a possessive or
    the object of an "advance/strengthen ..." verb ("advancing the United
    States' capabilities", "to Advance U.S. Quantum Computing"), i.e. the
    country is a beneficiary, not a party to a relation. Possessives followed
    by a relational noun ("Germany's funding of ...", "the European Union's
    Horizon Europe ... programme") or directly by the partner's own name
    ("India's National Quantum Mission (NQM)") do not count."""
    partner_forms = _name_forms(partner, alias_index) if partner else []
    # "Japan's quantum technology innovation hub" vs partner "... Hubs"
    partner_forms += [f[:-1] for f in partner_forms if len(f) > 4 and f.endswith("s")]
    mentions = 0
    for form in _name_forms(country, alias_index):
        pattern = r"(?<![A-Za-z0-9])" + re.escape(form) + (r"(?![A-Za-z0-9])" if form[-1].isalnum() else "")
        for m in re.finditer(pattern, sentence, flags=re.I if len(form) > 3 else 0):
            mentions += 1
            after = sentence[m.end():]
            before = sentence[: m.start()]
            possessive = re.match(r"^(?:'s|’s|'|’)(?!\w)", after) is not None
            if possessive:
                rest = re.sub(r"^(?:'s|’s|'|’)", "", after)
                if RELATIONAL_NOUN_AFTER_POSSESSIVE_RE.match(rest):
                    return False
                head = rest.lstrip()[:80].lower()
                if any(head.startswith(f.lower()) or re.match(r"^(?:[\w-]+\s+){1,3}" + re.escape(f.lower()), head)
                       for f in partner_forms):
                    return False
                continue
            if BENEFICIARY_VERB_RE.search(before[-40:]):
                continue
            return False
        if mentions:
            break  # longest matching form decided it
    return mentions > 0


def should_drop(edge: dict, alias_index: dict | None = None, category_index: dict | None = None) -> bool:
    text = combined_text(edge)
    phrase = normalize_text(edge.get("interaction_phrase", ""))

    if not schema_ok(edge):
        return True

    if not actors_ok(edge):
        return True

    if not malformed_ok(edge):
        return True

    if has_pattern(DROP_TEXT_PATTERNS, text):
        return True

    strong_relation = re.search(
        r"\bin collaboration with\b|\bcollaboration between\b|\bcontrolling shareholder\b|\bhas developed\b|\bestablished\b|\bspun off from\b|\bfounded\b",
        text,
        flags=re.I,
    )

    if has_pattern(BAD_PHRASE_PATTERNS, phrase) and not strong_relation:
        return True

    source = edge.get("source_actor", "")
    target = edge.get("target_actor", "")
    sentence = edge.get("occurrence_sentence", "")

    # Vague group / pronoun as an endpoint ("Staatsregierung -> Start-ups",
    # "We -> startups"): not an actor relation, whatever the verb. Only the
    # endpoints count -- a sentence that merely contains "researchers" next
    # to two named actors is fine.
    if is_vague_endpoint(source) or is_vague_endpoint(target):
        return True

    # Same organisation under two names ("Intel" / "Intel Corporation").
    if is_self_relation(source, target):
        return True

    # Two countries in a comparison / ranking sentence ("China invested four
    # times more than the U.S.", "led by countries like the US, EU and China").
    if (is_country_like(source, category_index) and is_country_like(target, category_index)
            and COMPARISON_RE.search(f"{edge.get('interaction_phrase', '')} {sentence}")
            and not FUNDING_FLOW_RE.search(sentence)):
        return True

    # A country that is only a beneficiary/possessive ("advancing the United
    # States' capabilities", "to Advance U.S. Quantum Computing").
    for country, other in ((source, target), (target, source)):
        if (is_country_like(country, category_index) and not is_country_like(other, category_index)
                and country_only_beneficiary(country, sentence, alias_index, partner=other)):
            return True

    # Two people who are only listed in the same speaker line-up.
    if is_speaker_list_pair(edge, alias_index, category_index):
        return True

    # A media outlet that merely covers / features an actor or shows up as a
    # logo ("Aerospace America Features BQP ...", "[![Forbes](...logo.svg)]").
    if ((is_media(source, category_index) or is_media(target, category_index))
            and COVERAGE_RE.search(f"{edge.get('interaction_phrase', '')} {sentence}")):
        return True

    # Speech-only is not an interaction unless it also contains a stronger action.
    if has_pattern(LOW_VALUE_SPEECH_ONLY, text) and not has_real_evidence(edge):
        return True

    # Do not keep no_explicit_relation as a garbage bucket.
    if edge.get("relation_label") == "no_explicit_relation" and not has_real_evidence(edge):
        return True

    if not actors_appear_in_sentence(edge, alias_index) and not has_real_evidence(edge):
        return True

    list_collaboration_edge = re.search(
        r"\bcollaboration between\b|\bincluding:\s*\.\.\.",
        text,
        flags=re.I,
    )

    if not relation_phrase_links_actors(edge, alias_index) and not list_collaboration_edge:
        return True

    if re.search(r"\bcollaboration between\b", text, flags=re.I):
        edge["relation_label"] = "networking"
        edge["relation_label_confidence"] = "medium"
        return False

    return False


def infer_relation_label(edge: dict) -> dict:
    text = evidence_text(edge)

    for label in [
        "collaborative_leadership",
        "technology_transfer",
        "networking",
        "substitution",
        "collaboration_conflict_moderation",
    ]:
        if has_pattern(_usable_patterns(label, edge), text):
            edge["relation_label"] = label
            edge["relation_label_confidence"] = "high"
            return edge

    edge["relation_label"] = "no_explicit_relation"
    edge["relation_label_confidence"] = "low"
    return edge


def _mention_position(name: str, sentence: str) -> int:
    """Character offset of the first mention of `name` in `sentence` (-1 if
    none is found), trying the full name, then the name without its
    parenthetical, then its abbreviation."""
    forms = [normalize_text(name), re.sub(r"\s*\([^)]*\)\s*$", "", normalize_text(name)).strip(),
             _extract_abbreviation(name)]
    positions = []
    for form in forms:
        if len(form) < 2:
            continue
        m = re.search(r"(?<![A-Za-z0-9])" + re.escape(form) + r"(?![A-Za-z0-9])", sentence, flags=re.I)
        if m:
            positions.append(m.start())
    return min(positions) if positions else -1


def _is_passive_agent(name: str, sentence: str) -> bool:
    """`name` is introduced by "by" ("set up by the European Union", "co-led
    by DCVC and Kembara"), i.e. it is the one acting."""
    for form in {normalize_text(name), re.sub(r"\s*\([^)]*\)\s*$", "", normalize_text(name)).strip()}:
        if len(form) < 2:
            continue
        pattern = (r"\bby\s+(?:the\s+)?(?:[^.;:,()]{0,60}?(?:,|\band\b)\s+(?:the\s+)?)?"
                   + re.escape(form) + r"(?![A-Za-z0-9])")
        if re.search(pattern, sentence, flags=re.I):
            return True
    return False


def pick_mirror_direction(a: dict, b: dict) -> dict:
    """Which of two mirror edges (A -> B and B -> A, same sentence, same
    label) to keep: the one whose source is the passive agent ("... by X"),
    else the one whose source is mentioned first in the sentence (the subject
    of an active sentence), else the one extracted first (`a`)."""
    sentence = normalize_text(a.get("occurrence_sentence", ""))
    agent_a = _is_passive_agent(a.get("source_actor", ""), sentence)
    agent_b = _is_passive_agent(b.get("source_actor", ""), sentence)
    if agent_a != agent_b:
        return a if agent_a else b
    pos_a = _mention_position(a.get("source_actor", ""), sentence)
    pos_b = _mention_position(b.get("source_actor", ""), sentence)
    if pos_a >= 0 and pos_b >= 0 and pos_a != pos_b:
        return a if pos_a < pos_b else b
    return a


def dedupe_edges(edges: list[dict]) -> list[dict]:
    """One edge per relation per sentence.

    Two edges are the same relation when they join the same two actors (in
    either direction), carry the same relation_label and come from the same
    sentence of the same document and page. This covers exact repeats and
    mirror duplicates (A -> B and B -> A extracted from one sentence). For a
    mirror pair the direction is chosen by pick_mirror_direction(). Edges from
    different sentences are never merged here: each is separate evidence, and
    merge_all.py already collapses symmetric labels across directions.
    """
    kept: dict[tuple, int] = {}
    deduped: list[dict] = []

    for edge in edges:
        source = normalize_name(edge.get("source_actor", ""))
        target = normalize_name(edge.get("target_actor", ""))
        pair = tuple(sorted([source, target]))

        key = (
            pair,
            str(edge.get("relation_label", "")),
            normalize_name(edge.get("occurrence_sentence", "")),
            str(edge.get("source_document", "")).strip(),
            str(edge.get("page", "")).strip(),
        )

        if key not in kept:
            kept[key] = len(deduped)
            deduped.append(edge)
            continue

        first = deduped[kept[key]]
        if normalize_name(first.get("source_actor", "")) != source:
            deduped[kept[key]] = pick_mirror_direction(first, edge)

    return deduped

def clean_phrase(text: str) -> str:
    text = normalize_text(text)

    text = re.sub(r"\s+,", ",", text)
    text = re.sub(r",\s*$", "", text)

    if len(text.split()) > 12:
        text = " ".join(text.split()[:12])

    return text

def main():
    # Handle the case where step 3 produced no input -- typically because the
    # actor extraction found nothing (dead domain, paywall, JS-only site, etc).
    # interactions_pdf.py / interactions_site.py prints "No valid actors found,
    # skipping." and exits without writing 3_interaction_results.json. We
    # should write an empty 4_edges.json and exit cleanly so downstream steps
    # (helix, network viz) still run and produce a (possibly empty) graph.
    if not INPUT_JSON.exists():
        OUTPUT_JSON.write_text("[]\n", encoding="utf-8")
        print(f"No input ({INPUT_JSON.name} missing -- upstream produced no edges). "
              f"Wrote empty {OUTPUT_JSON}.")
        return

    raw_edges = json.loads(INPUT_JSON.read_text(encoding="utf-8"))
    alias_index = load_alias_index(ACTOR_NODES_JSON)
    category_index = load_category_index(ACTOR_NODES_JSON)

    cleaned = []

    for edge in raw_edges:
        if not isinstance(edge, dict):
            continue

        edge = clean_edge_fields(edge)

        edge["interaction_phrase"] = clean_phrase(edge.get("interaction_phrase", ""))
        edge["occurrence_sentence"] = normalize_text(edge.get("occurrence_sentence", ""))

        if should_drop(edge, alias_index, category_index):
            continue

        edge = infer_relation_label(edge)

        if should_drop(edge, alias_index, category_index):
            continue

        cleaned.append(edge)

    cleaned = dedupe_edges(cleaned)

    OUTPUT_JSON.write_text(
        json.dumps(cleaned, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print(f"Saved {OUTPUT_JSON} with {len(cleaned)} cleaned interactions.")


if __name__ == "__main__":
    main()