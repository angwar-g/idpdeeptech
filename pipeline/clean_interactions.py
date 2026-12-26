import importlib.util
import json
import re
from pathlib import Path

from edge_verdicts import VERDICTS_FILE, apply_verdicts, load_verdict_file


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

# Author byline ("By Jane Doe and John Roe"). Case-sensitive and only at the
# start of the sentence: matched anywhere and case-insensitively it also hit
# ordinary sentences ("supported by EU funds and aims to ...", "founded in
# 2019 by Kevin Kane and Andrew McElroy").
BYLINE_RE = re.compile(
    r"^\W{0,3}(?:(?:Written|Posted|Reported|Edited)\s+)?[Bb]y\s+[A-Z][A-Za-z\-]+\s+[A-Z][A-Za-z\-]+"
    r"\s+and\s+[A-Z][A-Za-z\-]+\s+[A-Z][A-Za-z\-]+\b"
)

DROP_TEXT_PATTERNS = [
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
    r"initiative|mission|ministry|government|agency|strateg(?:y|ies)|roadmap)\b",
    re.I,
)
# The partner is named as the one who invests in or funds the country
# ("Investments by manufacturers such as Ford ... expand Türkiye's ...").
INVESTOR_BEFORE_PARTNER_RE = re.compile(
    r"\b(?:investments?|funding|financing|grants?|loans?|capital)\s+(?:from|by)\b[^.;]{0,60}$", re.I,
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
    r"|\bwrites?\b|\bwrote\b|\blogo\b|!\[|\btold\b|\bquot(?:e|es|ed|ing)\b|\bspeaking (?:to|with)\b",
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
        r"\bdeliver(?:s|ed|ing|y|ies)?\b",          # "deliver to", "the delivery of"
        r"\bexport(?:s|ed|ing)? to\b",
        r"\bsuppl(?:y|ies|ied|ying|ier|iers)\b",
        # Customer / supplier relations stated without one of the verbs above.
        r"\binstall(?:s|ed|ing|ation|ations)\b",
        r"\bprocur(?:e|es|ed|ing|ement)\b",
        r"\bpurchas(?:e|es|ed|ing)\b",
        r"\b(?:bought|sold|sells?|selling)\b",
        r"\bproviders?\b",
        r"\b(?:customers?|clients?)\b",
        r"\bcloud platform\b",
        r"\bapplication development\b",
        r"\bmarket-ready\b",
    ],
    "collaborative_leadership": [
        r"\bestablish(?:es|ed|ing|ment)?\b",
        r"\b(?:co-?)?found(?:ed|ing|ers?)\b",          # founded/co-founded/founder; not "found"
        # "launched a collaboration" is the collaboration, not a founding act.
        r"\blaunch(?:es|ed|ing)?\b(?!\s+(?:(?:a|an|the|their|its|new|joint|strategic)\s+)*"
        r"(?:collaboration|partnership|cooperation|alliance|joint|partner))",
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
        # Funding and investment stated as a noun or with other verbs.
        r"\bgrant(?:s|ed)?\b",
        r"\brais(?:e|es|ed|ing)\b",                  # "raised ... from investors"
        r"\b(?:funding|investment|financing|seed|series [a-e]|pre-seed) rounds?\b",
        r"\banchored by\b",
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
        r"\bjoin(?:s|ed|ing)? forces\b",
        r"\bjointly announced\b",
        r"\btogether\b",
        r"\bteam(?:s|ed|ing)? up\b",
        r"\bwork(?:s|ed|ing)? (?:closely )?with\b",
        r"\bagreements?\b",
        r"\bmou\b",
        r"\bmemorand(?:um|a) of understanding\b",
        r"\bco-?(?:develop|build|built|creat|design|host|organi[sz]|fund|lead|led|direct)\w*",
        # Deals and structural ties stated without one of the words above.
        r"\bdeals?\b",
        r"\b(?:pacts?|tie-?ups?)\b",
        r"\brelationships?\b",
        r"\bsigned\b",
        r"\b(?:founding|core|full|associate|new|newest|latest|first|charter|board|consortium|alliance|network) members?\b",
        r"\bmembers? (?:include|including|are|were)\b",
        r"\bpart of\b",
        r"\b(?:based|located|housed) (?:at|within)\b",
        r"\b(?:operated|run) by\b",
        r"\bsubsidiar(?:y|ies)\b",
        r"\b(?:division|unit|branch|arm|department|institute|lab|laboratory) of\b",
        # Co-research between institutions ("researchers from A and B").
        r"\b(?:researchers|scientists|engineers|physicists|teams?|groups?) (?:from|at)\b",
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
        r"\bliefer(?:t|n|te|ten|ung|ant)\w*",
        r"\bbeschaff\w*",
        r"\bkunden?\b",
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
        r"\bvertr(?:ag|äge)\w*",
        r"\bteil (?:des|der|von)\b",
        r"\bbetrieben von\b",
        r"\btochter(?:gesellschaft|unternehmen|firma)\w*",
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
    for form in partner_forms:
        for m in re.finditer(r"(?<![\w])" + re.escape(form) + r"(?![\w])", sentence, flags=re.I):
            if INVESTOR_BEFORE_PARTNER_RE.search(sentence[:m.start()]):
                return False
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


# ---------------------------------------------------------------------------
# Where the two endpoints stand in the sentence.
#
# Most rules below look at the PAIR, not at the whole sentence: they find the
# two endpoint mentions that stand closest together and look at the text
# between them (the "gap"). "Alice Smith, CEO of Beta Corp" has the gap
# ", CEO of "; "Beta Corp, Gamma Ltd and Delta AG" has the gaps ", " and
# " and ". A word that is in the sentence but not between the two actors
# ("A partnered with B to compete against C" for the pair A-B) does not count.
# ---------------------------------------------------------------------------

# Titles and suffixes that are not part of a person's surname.
PERSON_NAME_NOISE = {
    "dr", "drs", "prof", "professor", "mr", "mrs", "ms", "sir", "dame", "lord", "lady", "phd", "ph", "d",
    "jr", "sr", "td", "mp", "mep", "frs", "obe", "mbe", "cbe", "hon", "rev", "senator", "minister",
    "president", "governor", "secretary", "chancellor", "dean", "director", "ceo",
}
# First words that do not identify an organisation on their own ("University
# of ...", "National ..."). A distinctive first word ("Zapata", "Purdue") may
# stand for the full name ("Zapata Computing", "Purdue University").
GENERIC_NAME_WORDS = {
    "the", "university", "universität", "universidad", "université", "universita", "università", "national",
    "international", "institute", "institut", "center", "centre", "department", "office", "ministry",
    "federal", "european", "american", "british", "german", "french", "chinese", "japanese", "korean",
    "indian", "canadian", "australian", "swiss", "dutch", "global", "quantum", "new", "united", "royal",
    "state", "school", "college", "research", "science", "sciences", "technology", "technologies",
    "advanced", "applied", "general", "digital", "first", "north", "south", "east", "west", "central",
    "northern", "southern", "eastern", "western", "air", "army", "naval", "navy", "world", "joint",
    "laboratory", "lab", "labs", "agency", "bureau", "council", "committee", "foundation", "fund",
    "association", "society", "academy", "group", "bank", "network", "alliance", "consortium",
    "programme", "program", "initiative", "project", "hub", "park", "city", "county", "government",
    "open", "smart", "future", "deep", "data", "cloud", "high", "senate", "house", "bundesministerium",
    "fraunhofer", "max", "leibniz", "helmholtz", "us", "uk", "eu",
}
FORM_CONNECTORS = {"of", "the", "and", "for", "&", "de", "du", "des", "la", "le", "der", "die", "das", "für", "und", "at"}

# Pronouns and definite descriptions that can stand for an endpoint which is
# not named in the sentence ("The company has partnerships with ...",
# "He currently works at ...").
PERSON_ANAPHOR_RE = re.compile(
    r"\b(?:[Hh]e|[Ss]he|[Hh]is|[Hh]er|[Hh]im|[Hh]imself|[Hh]erself|I|[Mm]y|[Ee]r|[Ss]eine?[mnrs]?|[Ii]hre?[mnrs]?)\b"
)
THIRD_PERSON_PRONOUN_RE = re.compile(
    r"(?:[Ii]ts?|[Tt]hey|[Tt]heir|[Tt]hem|[Hh]e|[Ss]he|[Hh]is|[Hh]er|[Hh]im|[Hh]imself|[Hh]erself|[Ee]r|"
    r"[Ss]eine?[mnrs]?|[Ii]hre?[mnrs]?)"
)
ORG_ANAPHOR_RE = re.compile(
    r"\b(?:[Ii]ts?|[Tt]hey|[Tt]heir|[Tt]hem|[Ww]e|[Oo]ur|[Ww]ir|[Uu]nser\w*)\b"
    r"|\b[Tt]he (?:company|firm|startup|start-up|group|university|institute|institution|lab|laboratory|agency"
    r"|organi[sz]ation|centre|center|consortium|government|ministry|department|fund|bank"
    r"|(?:funding |investment |seed |financing |series [a-e] )?round)\b"
    r"|\b(?:[Dd]as Unternehmen|[Dd]ie Firma|[Dd]as Institut|[Dd]ie Universität|[Dd]ie Hochschule)\b"
)

# Words that make a gap more than an affiliation: a new clause, speech,
# modality or comparison.
CLAUSE_BREAK_RE = re.compile(
    r"[“”\"!?]|[.;:](?=\s|$)|\b(?:said|says|say|told|tells|added|adds|explained|noted|according|announced|"
    r"will|would|could|can|may|might|must|should|that|but|however|although|because|which|where|whereas|than|"
    r"compared|versus|vs|met|meets|visited|visits|spoke|speaks|speaking|presented|presents|sagte|sagt|erklärte|"
    r"dass|aber|während)\b",
    re.I,
)

ROLE_RE = re.compile(
    r"\b(?:ceo|cto|cfo|coo|cso|cio|cmo|cpo|cro|cdo|vp|svp|evp|chief|officers?|(?:co-?)?founders?|"
    r"(?:vice[- ])?presidents?|chair(?:man|woman|person|men|women|s)?|directors?|heads?|managers?|leads?|"
    r"leaders?|professors?|prof|lecturers?|researchers?|scientists?|engineers?|fellows?|members?|partners?|"
    r"analysts?|executives?|secretar(?:y|ies)|ministers?|senators?|governors?|chancellors?|deans?|provosts?|"
    r"rectors?|investigators?|postdocs?|students?|candidates?|advis[eo]rs?|trustees?|employees?|staff|faculty|"
    r"architects?|specialists?|evangelists?|strategists?|consultants?|spokes(?:person|man|woman)|ambassadors?|"
    r"commissioners?|administrators?|coordinators?|owners?|principals?|physicists?|chemists?|mathematicians?|"
    r"technologists?|developers?|editors?|correspondents?|reporters?|journalists?|counsel|attorneys?|lawyers?|"
    r"representatives?|delegates?|congress(?:man|woman)|alumn(?:us|a|i|ae)|graduates?|board|"
    r"geschäftsführer\w*|vorstand\w*|vorsitzende\w*|professorin\w*|leiter\w*|direktor\w*|gründer\w*|"
    r"mitgründer\w*|mitglied\w*|präsident\w*|wissenschaftler\w*|forscher\w*|mitarbeiter\w*|lehrstuhl\w*|"
    r"sprecher\w*|ministerin\w*|staatssekretär\w*|doktorand\w*|ingenieur\w*|referent\w*|bürgermeister\w*)\b",
    re.I,
)
EMPLOY_RE = re.compile(
    r"\b(?:works?|worked|working|joins?|joined|joining|serves?|served|serving|heads|headed|runs|ran|directs|"
    r"directed|chairs|chaired|(?:co-?)?founded|oversees|oversaw|manages|managed|teaches|taught|studied|recruited|"
    r"hired|appointed|named|elected|affiliated|affiliation|tenure|career|position|role|job|post|stint|time|"
    r"arbeitet\w*|leitet\w*|gründete\w*)\b",
    re.I,
)
# Leading roles: founding, running or chairing the organisation.
LEAD_ROLE_RE = re.compile(
    r"\b(?:(?:co-?)?founders?|founding|ceo|cto|cfo|coo|cso|cio|cmo|cpo|cro|cdo|chief|(?:vice[- ])?presidents?|"
    r"chair(?:man|woman|person|men|women|s)?|chaired|chairs|directors?|directs|directed|heads?|headed|leads?|"
    r"leaders?|principal investigator|managing|deans?|provosts?|rectors?|chancellors?|ministers?|governors?|"
    r"owners?|(?:co-?)?founded|runs|ran|geschäftsführer\w*|vorsitzende\w*|leiter\w*|direktor\w*|gründer\w*|"
    r"präsident\w*|ministerin\w*|gründete\w*|leitet\w*)\b",
    re.I,
)
# "member of the board of directors" is a membership, not a leading role.
BOARD_MEMBER_RE = re.compile(r"\b(?:members?|seats?) (?:of|on) (?:the|its|their) board(?: of directors)?\b", re.I)
# Only an organisation's unit or sub-body can be "of"/"at" another
# organisation with nothing else between the names.
ORG_UNIT_LINK_RE = re.compile(
    r"^\s*(?:,\s*)?(?:(?:a|an|the|its|which is|is|was)\s+)*"
    r"(?:(?:[a-z][\w-]*\s+){0,3}?(?:part|unit|division|department|subsidiary|branch|arm|institute|centre|center|lab|laboratory|school|"
    r"faculty|college|spin-?off|spin-?out|affiliate|entity|agency|office|bureau|directorate|section|campus|member)"
    r"\s+)?(?:of|at|within|under)\s+(?:the\s+)?$",
    re.I,
)

# Pair-level context that is not a relation between the two actors.
RIVALRY_RE = re.compile(
    r"\b(?:rivals?|rivalry|competitors?|competing|compet(?:e|es|ed)|competition (?:between|with|from|against)|"
    # "the race between A and B", "racing against B"; not "a leader in the race for X"
    r"race(?=\s+(?:against|with|between|among)\b)|racing(?=\s+(?:against|with)\b)|outpac\w*|overtak\w*|overtook|surpass\w*|lags?|lagging|(?:fall|falls|fell|trail\w*) behind|"
    r"lost out to|beat(?:s|ing)?|catch(?:ing)? up|face off|threats?|threaten\w*|adversar\w*|"
    r"enem(?:y|ies)|versus|vs\.?|compared (?:to|with)|in comparison (?:to|with)|"
    r"(?:more|less|fewer|greater|larger|smaller|higher|lower|faster|bigger|better|stronger) than"
    # "more than 150 organisations", "more than $8 million": an amount, not a comparison
    r"(?!\s+(?:[$€£]\s?)?\d|\s+(?:a|an|one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|forty|fifty|"
    r"half|double|twice|a dozen|dozens|hundreds?|thousands?|millions?|billions?|doubled|tripled)\b)|"
    r"konkurren\w*|wettbewerb\w*|wettlauf\w*|rivalen?)(?![\w-])",
    re.I,
)
COOPERATION_RE = re.compile(
    r"\b(?:collaborat\w*|cooperat\w*|co-operat\w*|partner\w*|agreements?|together|jointly|joint|alliance|"
    r"teamed|teaming|signed|kooperation\w*|zusammenarbeit\w*|gemeinsam\w*)\b",
    re.I,
)
# The endpoint is where a work was published ("published in Nature", "by
# Cambridge University Press"), not an actor the other one dealt with.
PUBLICATION_BEFORE_RE = re.compile(
    r"(?:\b(?:published|appear(?:s|ed|ing)?|described|detailed|reported|printed|veröffentlicht)\s+"
    r"(?:[\w-]+\s+){0,3}?(?:in|im|in der)\s+(?:the\s+)?(?:(?:journal|magazine|(?:latest |new |current )?issue of"
    r"|proceedings of|fachzeitschrift|zeitschrift)\s+(?:the\s+)?)?"
    r"|\b(?:journal|fachzeitschrift|zeitschrift)\s+(?:the\s+)?)$",
    re.I,
)
PUBLISHER_NAME_RE = re.compile(r"\b(?:press|publish\w*|verlag|journals?|magazine|times|post|news|review)\b", re.I)
# Speaking at or attending an event, the endpoint being only the venue or
# the event's organiser.
TALK_VENUE_RE = re.compile(
    r"\b(?:speak(?:s|ing|er|ers)?|spoke|talks?|present(?:s|ed|ing|ation|ations|er|ers)?|keynotes?|"
    r"panel(?:s|ist|ists)?|webinars?|lectures?|seminars?|colloquium|attend(?:s|ed|ing|ees?)?|exhibit(?:s|ed|ing|or|ors)?|"
    r"booths?|appear(?:s|ed|ing)?|vortrag\w*|sprach|spricht)\b"
    r"(?:\s+[\w\-“”\"':]+){0,6}?\s+(?:at|during|on|in|bei|auf)\b",
    re.I,
)
# "X told Reuters", "said in an interview with the FT".
TOLD_GAP_RE = re.compile(
    r"^\W*(?:(?:has|had)\s+)?(?:told|tells|said (?:to|in an? (?:interview|statement|email) (?:with|to))|"
    r"speaking (?:to|with)|in an? (?:interview|statement|email) (?:with|to))\s+(?:the\s+)?$",
    re.I,
)
# Bills, rules and other proposals: a relation they would create does not
# exist yet. Only checked between the two actors (see proposal_only()).
PROPOSAL_NOUN_RE = re.compile(
    r"\b(?:bills?|legislation|legislative|proposal|proposed|draft|amendments?|rules?|resolution|"
    r"gesetzentwurf\w*|entwurf\w*|vorschlag\w*)\b|\bAct\b",
    re.I,
)
HYPOTHETICAL_RE = re.compile(
    # "proposed"/"proposing", not the noun ("research proposals" that were funded)
    r"\b(?:would|could|might|wants? to|seeks? to|aims? to|intends? to|plans? to|propos(?:ed|es|ing)|"
    r"if (?:passed|enacted|approved|adopted)|würde\w*|soll\w*|könnte\w*)\b",
    re.I,
)

# Enumerations. A gap that holds only list separators and further names
# ("Alpha Corp, Beta AG and Gamma Ltd") means the two actors are co-listed.
LIST_GAP_SEPARATOR_RE = re.compile(r";|,|&|\band\b|\bas well as\b|\balong with\b|\bplus\b|\bsowie\b|\bund\b")
NAME_WORD_CONNECTORS = FORM_CONNECTORS | {
    "on", "in", "y", "e", "di", "da", "del", "van", "von", "zu", "am", "an", "s", "inc", "ltd", "plc",
}
# An enumeration of this many items or more, whose items the sentence does
# not relate to each other, gives no pair relation (see colisted_list_size).
LONG_LIST_ITEMS = 4
# "a partnership between A, B, C and D": a stated joint act among the listed
# actors. Pairs of such a list are kept up to this size.
JOINT_LIST_MAX_ITEMS = 6
JOINT_BEFORE_LIST_RE = re.compile(
    r"(?:\b(?:between|among|amongst|zwischen)|\b(?:co-\w+|jointly \w+)\s+(?:by|with|von|mit)|\b(?:partnership|collaboration|cooperation|agreement|mou|"
    r"joint venture|kooperation|zusammenarbeit) (?:of|between|among|with|von|zwischen))\s+(?:the\s+|den\s+|der\s+)?$",
    re.I,
)
JOINT_AFTER_LIST_RE = re.compile(
    r"^(?:(?!\b(?:who|which|that|whose|where|die|der|das)\b)[^.;:]){0,60}?\b"
    r"(?:jointly|together|sign(?:s|ed|ing)?|agree(?:s|d|ing)?|partner(?:s|ed|ing)?|team(?:s|ed|ing)?(?: up)?|"
    r"join(?:s|ed|ing)? forces|announc(?:e|es|ed|ing)|launch(?:es|ed|ing)?|form(?:s|ed|ing)?|found(?:ed|ing)|"
    r"establish(?:es|ed|ing)?(?!\s+themselves)|unveil(?:s|ed|ing)?|collaborat\w*|cooperat\w*|co-\w+|"
    r"co(?:found|develop|author|lead|led|organi[sz]|sign|fund|direct|host)\w*|"
    r"gemeinsam\w*|unterzeichne\w*|vereinbar\w*|gründete\w*)\b",
    re.I,
)


def _plain_sentence(sentence: str) -> str:
    """The sentence as read: markdown links reduced to their text, URLs and
    emphasis marks removed. Character positions refer to this string."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", str(sentence or ""))
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[*_]{1,3}", "", text)
    return normalize_text(text)


def _person_surname(name: str) -> str:
    name = re.sub(r"\([^)]*\)", " ", name)
    words = [w for w in re.findall(r"[^\W\d_][\w'’-]*", name)
             if w.lower().strip(".") not in PERSON_NAME_NOISE]
    if len(words) >= 2 and len(words[-1]) >= 3 and words[-1][0].isupper():
        return words[-1]
    return ""


def _org_short_forms(name: str, other: str = "") -> list[str]:
    """Shortened forms of an organisation name that a sentence may use: the
    initials of its capitalised words ("Hitachi Cambridge Laboratory" ->
    "HCL") and a distinctive first word ("Zapata Computing" -> "Zapata")."""
    base = re.sub(r"\([^)]*\)", " ", normalize_text(name)).strip()
    words = re.findall(r"[^\W_][\w'’.&-]*", base)
    forms = []
    caps = [w for w in words if w.lower() not in FORM_CONNECTORS]
    if len(caps) >= 3 and all(w[0].isupper() for w in caps):
        forms.append("".join(w[0] for w in caps))
    if len(words) >= 2:
        first = words[0]
        other_words = {w.lower() for w in re.findall(r"[^\W_][\w'’.&-]*", normalize_text(other))}
        if (len(first) >= 4 and first[0].isupper() and first.lower() not in GENERIC_NAME_WORDS
                and first.lower() not in other_words and normalize_name(first) not in COUNTRY_NAMES):
            forms.append(first)
    return forms


def _form_spans(form: str, text: str, case_sensitive: bool) -> list[tuple[int, int]]:
    if len(form) < 2:
        return []
    pattern = r"(?<![\w])" + re.escape(form) + (r"(?![\w])" if form[-1].isalnum() else "")
    flags = 0 if case_sensitive or len(form) <= 3 else re.I
    return [(m.start(), m.end()) for m in re.finditer(pattern, text, flags)]


def mention_spans(name: str, text: str, alias_index: dict | None = None,
                  category_index: dict | None = None, other: str = "",
                  short_forms: bool = True) -> list[tuple[int, int]]:
    """Character spans where `name` is mentioned in `text` (a _plain_sentence).
    Full names and known aliases match case-insensitively; with short_forms
    also a person's surname and an organisation's initials or distinctive
    first word, case-sensitively."""
    spans = set()
    for form in _name_forms(name, alias_index):
        spans.update(_form_spans(form, text, False))
    if short_forms and not spans:
        if is_person(name, category_index):
            short = [_person_surname(name)]
        else:
            short = _org_short_forms(name, other)
        for form in short:
            if form and normalize_name(form) not in normalize_name(other).split():
                spans.update(_form_spans(form, text, True))
    return sorted(spans)


def _closest(spans_a, spans_b):
    """(span_a, span_b, nested) of the closest separate mentions of the two
    endpoints; nested=True only if every mention of one lies inside a
    mention of the other ("U.S." inside "U.S. Treasury Department")."""
    best = None
    overlap = None
    for a in spans_a:
        for b in spans_b:
            if a[0] < b[1] and b[0] < a[1]:
                overlap = overlap or (a, b)
                continue
            dist = b[0] - a[1] if a[0] < b[0] else a[0] - b[1]
            if best is None or dist < best[0]:
                best = (dist, a, b)
    if best:
        return best[1], best[2], False
    return (overlap[0], overlap[1], True) if overlap else None


def pair_layout(edge: dict, alias_index: dict | None = None, category_index: dict | None = None) -> dict | None:
    """The two closest mentions of source and target in the sentence:
    {"text", "a" (source span), "b" (target span), "gap", "first"
    ("source"/"target"), "nested"}. None if either is not named."""
    text = _plain_sentence(edge.get("occurrence_sentence", ""))
    src, tgt = edge.get("source_actor", ""), edge.get("target_actor", "")
    sa = mention_spans(src, text, alias_index, category_index, other=tgt)
    sb = mention_spans(tgt, text, alias_index, category_index, other=src)
    if not sa or not sb:
        return None
    a, b, nested = _closest(sa, sb)
    first = "source" if a[0] <= b[0] else "target"
    lo, hi = (a, b) if first == "source" else (b, a)
    gap = "" if nested else text[lo[1]:hi[0]]
    return {"text": text, "a": a, "b": b, "gap": gap, "first": first, "nested": nested}


def pair_context(edge: dict, alias_index: dict | None = None, category_index: dict | None = None) -> str:
    """The text between the two actors, or the interaction phrase when one
    of them is not named in the sentence."""
    layout = pair_layout(edge, alias_index, category_index)
    if layout is not None:
        return layout["gap"]
    return normalize_text(edge.get("interaction_phrase", ""))


def _other_actor_in(text: str, edge: dict, alias_index: dict | None) -> list[tuple[int, int]]:
    """Spans of known actors (from 2_actor_nodes.json) other than the two
    endpoints that are named inside `text`."""
    if not alias_index:
        return []
    own = set()
    for name in (edge.get("source_actor", ""), edge.get("target_actor", "")):
        own.add(normalize_name(name))
        own.update(normalize_name(a) for a in alias_index.get(normalize_name(name), []))
    spans = []
    seen = set()
    for key, names in alias_index.items():
        if key in own or len(key) < 3:
            continue
        for n in names:
            n = normalize_text(n)
            nk = normalize_name(n)
            if nk in seen or len(n) < 3 or nk in own or any(nk in o or o in nk for o in own if o):
                continue
            seen.add(nk)
            spans += _form_spans(n, text, False)
    return spans


def _affiliation_gap_ok(gap: str, person_first: bool, edge: dict, alias_index: dict | None) -> bool:
    """Does the text between a person and an organisation (or a unit and its
    parent) only name a role or a position at it?"""
    g = gap.strip()
    if person_first:
        if re.fullmatch(r"(?:\(|,|of|at|from|with)(?:\s+the)?", g, re.I):
            return True            # "Jane Doe (Beta Corp)", "Jane Doe of Beta Corp"
        # "Jane Doe, from the School of Physics at Beta University": a unit
        # of the organisation, named in capitals, in between.
        if re.fullmatch(r",?\s*(?:from|of|at|with|in)\s+(?:the\s+)?(?:[A-Z][\w'’&.-]*|of|and|for|the|&|\s)+?"
                        r"\s*(?:,\s*)?(?:at|of|in)?\s*(?:the\s+)?", gap) and not CLAUSE_BREAK_RE.search(gap):
            return _no_other_employer(gap, person_first, edge, alias_index)
    else:
        if re.fullmatch(r"['’]s?(?:\s+(?:own|longtime|long-time|new))?", g):
            return True            # "Beta Corp's Jane Doe"
        if g.startswith((",", ";", "(")):
            return False           # "..., Beta Corp, Professor Jane Doe": next list item
    if CLAUSE_BREAK_RE.search(gap) or len(re.findall(r"\w+", gap)) > 14:
        return False
    if not (ROLE_RE.search(gap) or EMPLOY_RE.search(gap)):
        return False
    if person_first and not re.search(r"(?:\b(?:of|at|for|with|from|in|within|by|bei|von|der|des|am|an)|[,(])\s*"
                                      r"(?:(?:the|its|their|his|her)\s+)?$", gap, re.I):
        return False               # the role must point at the organisation
    return _no_other_employer(gap, person_first, edge, alias_index)


def _no_other_employer(gap: str, person_first: bool, edge: dict, alias_index: dict | None) -> bool:
    """Another actor between them is fine only as a unit of this organisation
    ("researcher in QET Labs at the University of Bristol"), not as a second
    employer or list item ("CEO of Beta Corp, and Gamma AG")."""
    for s, e in _other_actor_in(gap, edge, alias_index):
        rest = gap[e:] if person_first else gap[:s]
        if re.fullmatch(r"\s*(?:\([^)]*\))?\s*(?:,\s*)?(?:(?:at|of|in|within)\s+(?:the\s+)?)?(?:['’]s\s+)?", rest, re.I):
            continue                # a unit inside this organisation
        if person_first and re.search(r"\b(?:and|&)\s+(?:(?:a|an|the|also|now)\s+)?(?:[\w-]+\s+){0,3}?"
                                      + ROLE_RE.pattern + r"\s+(?:of|at|for|with)\s+(?:the\s+|its\s+|their\s+)?$",
                                      rest, re.I):
            continue                # "... at Beta Institute and director of its Gamma Lab"
        if person_first and re.search(r"\b(?:recruited|hired|appointed|named|joined|joins|moved to|now (?:at|with))\b"
                                      r"[^,;]{0,30}$", rest, re.I):
            continue                # "a former Beta faculty member recruited by Gamma"
        return False
    return True


def affiliation_role(edge: dict, alias_index: dict | None = None, category_index: dict | None = None) -> str | None:
    """A person's position at an organisation, read from the sentence: the
    role text ("CEO of", "professor at", "'s") if the sentence presents the
    person as holding a job, title, membership or former role there, else
    None. Covers appositions ("Jane Doe, CEO of Beta Corp"), titles before
    the name ("Beta Corp CEO Jane Doe", "Beta Corp's Jane Doe"), quote
    attributions (", said Jane Doe, professor at Beta University"), a
    pronoun ("She is a member of ...") and a fronted role ("As CEO of Beta
    Corp, I ...")."""
    src, tgt = edge.get("source_actor", ""), edge.get("target_actor", "")
    if is_person(src, category_index) and not is_person(tgt, category_index):
        person, org = src, tgt
    elif is_person(tgt, category_index) and not is_person(src, category_index):
        person, org = tgt, src
    else:
        return None
    text = _plain_sentence(edge.get("occurrence_sentence", ""))
    org_spans = mention_spans(org, text, alias_index, category_index, other=person)
    if not org_spans:
        return None
    person_spans = mention_spans(person, text, alias_index, category_index, other=org)
    anaphor = not person_spans
    if anaphor:
        person_spans = [(m.start(), m.end()) for m in PERSON_ANAPHOR_RE.finditer(text)]
    for o in org_spans:
        # Fronted role: "As CEO of Beta Corp, I ...", "While at Beta Corp, he ...".
        clause = re.split(r"[.;:!?“”\"]", text[:o[0]])[-1]
        if (re.fullmatch(r"\s*(?:(?:as|while|when|before|after|since|during)\b|(?:a|an|the|former)\s)[^,]{0,60}?"
                         r"\b(?:at|with|of|for|in)\s+(?:the\s+)?", clause, re.I)
                and (ROLE_RE.search(clause) or EMPLOY_RE.search(clause) or re.search(r"\b(?:while|when)\s+at\b", clause, re.I))
                and any(o[1] < p[0] <= o[1] + 40 and re.fullmatch(r"[^.;:]*,\s*(?:[\w-]+\s+){0,2}", text[o[1]:p[0]])
                        for p in person_spans)):
            return clause.strip()
        # "the acting chief technology officer of the Navy, Jane Doe"
        if (re.search(ROLE_RE.pattern + r"(?:\s+[\w&-]+){0,3}?\s+(?:of|at|for)\s+(?:the\s+)?$", clause, re.I)
                and not CLAUSE_BREAK_RE.search(clause[-60:])
                and any(re.fullmatch(r"\s*(?:\([^)]*\))?\s*,\s*", text[o[1]:p[0]]) for p in person_spans if p[0] > o[1])):
            return clause[-60:].strip()
        for p in person_spans:
            if p[0] < o[1] and o[0] < p[1]:
                continue
            person_first = p[0] < o[0]
            gap = text[p[1]:o[0]] if person_first else text[o[1]:p[0]]
            if anaphor and not person_first:
                continue
            if _affiliation_gap_ok(gap, person_first, edge, alias_index):
                return gap.strip() or "'s"
            # "Jane Doe, a Beta Corp senior engineer, ...": role after the name.
            post = re.split(r"[,;:.()“”\"]", text[o[1]:o[1] + 80])[0]
            if (person_first and re.fullmatch(r"\s*,\s*(?:(?:a|an|the|former|then|now)\s+)?", gap, re.I)
                    and re.fullmatch(r"(?:['’]s)?\s*(?:[\w-]+\s+){0,3}?", post[:ROLE_RE.search(post).start()]
                                     if ROLE_RE.search(post) else "x")
                    and not CLAUSE_BREAK_RE.search(post)):
                return post.strip()
    return None


def unit_of_parent(edge: dict, alias_index: dict | None = None, category_index: dict | None = None) -> bool:
    """Two organisations, one named as a unit of the other: "DARPA's Defense
    Sciences Office", "the Department of Chemistry at Beta University", "the
    Graduate School of Beta University", "MIT's Center for Quantum
    Engineering" (the parent inside the unit's name). Countries are left
    out: "Germany's IQM" names a nationality, not a parent."""
    src, tgt = edge.get("source_actor", ""), edge.get("target_actor", "")
    if is_person(src, category_index) or is_person(tgt, category_index):
        return False
    if is_country_like(src, category_index) or is_country_like(tgt, category_index):
        return False
    for unit, parent in ((src, tgt), (tgt, src)):
        pk = _entity_core(parent)
        if pk and re.search(r"(?<!\w)" + re.escape(" ".join(pk)) + r" s(?!\w)", normalize_name(unit)):
            return True             # "MIT's Center for Quantum Engineering" vs "MIT"
    layout = pair_layout(edge, alias_index, category_index)
    if layout is None or layout["nested"]:
        return False
    gap = layout["gap"]
    # Parent first, possessive: "DARPA's Defense Sciences Office".
    if re.fullmatch(r"['’]s?\s*", gap):
        return True
    # Unit first: "Office of Science of the Department of Energy",
    # "Center for X at Beta University", "Unit, part of Beta Group".
    return bool(ORG_UNIT_LINK_RE.match(gap))


def _strip_board(text: str) -> str:
    return BOARD_MEMBER_RE.sub(" member ", text)


def affiliation_label(role_text: str) -> str:
    """collaborative_leadership for founding, running or chairing the
    organisation, networking for employment and membership."""
    return "collaborative_leadership" if LEAD_ROLE_RE.search(_strip_board(role_text)) else "networking"


def _list_word_ok(word: str) -> bool:
    return (word[:1].isupper() or word[:1].isdigit() or word.lower() in NAME_WORD_CONNECTORS
            or not re.search(r"[a-z]", word))


def _name_like(piece: str) -> bool:
    words = re.findall(r"[^\W_][\w'’.\-]*", piece)
    return bool(words) and all(_list_word_ok(w) for w in words)


def _mask_parens(text: str) -> str:
    """Blank out parentheses and inserted abbreviations (", or AFOSR,"),
    keeping all character positions."""
    prev = None
    while prev != text:
        prev = text
        text = re.sub(r"\([^()]*\)", lambda m: " " * len(m.group(0)), text)
    return re.sub(r",\s*or\s+[A-Z][A-Z0-9&.-]+(?=\s*,)", lambda m: " " * len(m.group(0)), text)


_ACTOR_SPAN_CACHE: dict = {}


def _actor_spans(text: str, alias_index: dict | None) -> list[tuple[int, int]]:
    """Spans of every known actor name (2_actor_nodes.json) in `text`."""
    key = (text, id(alias_index))
    if key not in _ACTOR_SPAN_CACHE:
        if len(_ACTOR_SPAN_CACHE) > 5000:
            _ACTOR_SPAN_CACHE.clear()
        names = {normalize_text(n) for names in (alias_index or {}).values() for n in names}
        low = text.lower()
        spans = []
        for n in names:
            if len(n) >= 2 and n.lower() in low:
                spans += _form_spans(n, text, False)
        _ACTOR_SPAN_CACHE[key] = spans
    return _ACTOR_SPAN_CACHE[key]


def colisted_list_bounds(edge: dict, alias_index: dict | None = None,
                         category_index: dict | None = None) -> tuple[int, int, int]:
    """(items, start, end) of the enumeration in which both endpoints are
    only items ("Alpha Corp, Beta AG, Gamma Ltd and Delta SA signed ...":
    4 items for Alpha-Beta); (0, 0, 0) if the sentence puts something else
    between them ("Alpha Corp with Beta AG, Gamma Ltd and Delta SA": Alpha
    is the lead) or one is only part of an item ("..., and the Kavli
    Institute at Caltech")."""
    layout = pair_layout(edge, alias_index, category_index)
    if layout is None or layout["nested"]:
        return 0, 0, 0
    text = _mask_parens(layout["text"])
    lo, hi = sorted([layout["a"], layout["b"]])
    pieces = LIST_GAP_SEPARATOR_RE.split(text[lo[1]:hi[0]])
    if len(pieces) < 2:
        return 0, 0, 0
    first, last, middle = pieces[0], pieces[-1], pieces[1:-1]
    if (not re.fullmatch(r"[\s.]*(?:(?:inc|ltd|llc|plc|gmbh|ag|sa|corp)\.?)?[\s.]*", first, re.I)
            or not re.fullmatch(r"\s*(?:the|die|der|das)?\s*", last, re.I)
            or not all(_name_like(p) for p in middle if p.strip(" .-–—"))):
        return 0, 0, 0
    # Count the items of the whole enumeration around the two mentions.
    seps = [(m.start(), m.end()) for m in LIST_GAP_SEPARATOR_RE.finditer(text)]
    bounds = [0] + [x for sp in seps for x in sp] + [len(text)]
    segments = [(bounds[i], bounds[i + 1]) for i in range(0, len(bounds), 2)]
    idx_lo = max(i for i, (st, _) in enumerate(segments) if st <= lo[0])
    idx_hi = max(i for i, (st, _) in enumerate(segments) if st <= hi[0])
    left, start = idx_lo, lo[0]
    while left > 0:
        prev = text[segments[left - 1][0]:segments[left - 1][1]]
        if not prev.strip(" .-–—"):
            left -= 1               # ", and" / ", along with": nothing between
            continue
        if _name_like(prev):
            left -= 1
            start = segments[left][0]
            continue
        words = list(re.finditer(r"[^\W_][\w'’.\-]*", prev))
        if words and words[-1].group(0)[:1].isupper():
            left -= 1               # "Founding members include Alpha Corp"
            tail = len(words) - 1
            while tail > 0 and _list_word_ok(words[tail - 1].group(0)):
                tail -= 1
            start = segments[left][0] + words[tail].start()
        break
    right, end = idx_hi, hi[1]
    while right < len(segments) - 1:
        nxt = text[segments[right + 1][0]:segments[right + 1][1]]
        if not nxt.strip(" .-–—"):
            right += 1
            continue
        if _name_like(nxt):
            right += 1
            end = segments[right][1]
            continue
        words = list(re.finditer(r"[^\W_][\w'’.\-]*", nxt))
        if words and words[0].group(0)[:1].isupper():
            right += 1              # "... and Delta SA signed the deal"
            head = 0
            while head + 1 < len(words) and _list_word_ok(words[head + 1].group(0)):
                head += 1
            end = segments[right][0] + words[head].end()
        break
    # Items are the segments that name an actor (descriptors such as "the
    # Ford Professor of Engineering" between names are not items); without
    # an actor list every non-empty segment counts.
    spans = _actor_spans(layout["text"], alias_index) if alias_index else None
    items = 0
    for st, en in segments[left:right + 1]:
        st, en = max(st, start), min(en, end)
        if not text[st:en].strip(" .-–—"):
            continue
        if spans is None or any(st <= a < en for a, _ in spans) or st <= lo[0] < en or st <= hi[0] < en:
            items += 1
    return items, start, end


def colisted_list_size(edge: dict, alias_index: dict | None = None, category_index: dict | None = None) -> int:
    return colisted_list_bounds(edge, alias_index, category_index)[0]


def is_long_list_pair(edge: dict, alias_index: dict | None = None, category_index: dict | None = None) -> bool:
    """Both endpoints are only items of one long enumeration and the sentence
    states no relation between them: a clique of co-listed names. Kept are
    pairs of a stated joint act of a not too long list ("a partnership
    between A, B, C, D and E", "A, B, C, D and E today signed ..."), and a
    person next to an organisation in a "Name, Organisation, Name, ..." list
    (an affiliation, see affiliation_role)."""
    n, start, end = colisted_list_bounds(edge, alias_index, category_index)
    if n < LONG_LIST_ITEMS:
        return False
    text = _plain_sentence(edge.get("occurrence_sentence", ""))
    if n <= JOINT_LIST_MAX_ITEMS and (JOINT_BEFORE_LIST_RE.search(text[max(0, start - 60):start])
                                      or JOINT_AFTER_LIST_RE.search(text[end:end + 80])):
        return False
    if affiliation_role(edge, alias_index, category_index) is not None:
        return False
    return True


def non_relation_context(edge: dict, alias_index: dict | None = None, category_index: dict | None = None) -> str:
    """Why the words between the two actors are not a relation between them
    ('' if they may be one): rivalry or comparison, publication venue,
    talk venue, a newspaper being told something, a proposal that is not
    in force yet."""
    layout = pair_layout(edge, alias_index, category_index)
    phrase = normalize_text(edge.get("interaction_phrase", ""))
    gap = layout["gap"] if layout else phrase
    sentence = _plain_sentence(edge.get("occurrence_sentence", ""))

    rivalry = list(RIVALRY_RE.finditer(gap))
    if rivalry and not COOPERATION_RE.search(gap[rivalry[-1].end():]):
        return "rivalry"
    if layout and re.fullmatch(r"\W*(?:and|&|or|,)\W*(?:(?:the|former|then|current)\s+)?(?:[A-Z][\w.-]*\s+){0,2}", gap):
        first = min(layout["a"], layout["b"])
        last = max(layout["a"], layout["b"])
        if (RIVALRY_RE.search(sentence[max(0, first[0] - 50):first[0]])
                and not COOPERATION_RE.search(sentence[last[1]:])):
            return "rivalry"        # "the race between A and B", "rivals A and B"
    if layout:
        for span, name in ((layout["a"], edge.get("source_actor", "")), (layout["b"], edge.get("target_actor", ""))):
            before = sentence[max(0, span[0] - 60):span[0]]
            if PUBLICATION_BEFORE_RE.search(before):
                return "publication"
            # "published by Cambridge University Press": only a publisher,
            # not an author organisation ("a paper published by Dstl").
            if (re.search(r"\bpublished\s+by\s+(?:the\s+)?$", before, re.I)
                    and (is_media(name, category_index) or PUBLISHER_NAME_RE.search(name))):
                return "publication"
        if TOLD_GAP_RE.match(gap):
            return "told"
    if (TALK_VENUE_RE.search(gap) and not COOPERATION_RE.search(gap)
            and not _specific_label(gap)):
        return "talk venue"
    if layout:
        for span in (layout["a"], layout["b"]):
            before = re.split(r"[.;:!?“”\"]", sentence[max(0, span[0] - 60):span[0]])[-1]
            if (re.search(TALK_VENUE_RE.pattern + r"\s+(?:the\s+)?$", before, re.I)
                    and not _specific_label(gap) and not COOPERATION_RE.search(gap)):
                return "talk venue"     # "In a recent presentation at the University of X, ..."
    if PROPOSAL_NOUN_RE.search(sentence) and HYPOTHETICAL_RE.search(gap):
        return "proposal"
    return ""


# Evidence words that say little about the KIND of relation ("announced",
# "launched", "supports", "developed"): they still count as evidence, but a
# label is taken from them only when no more specific word is found.
GENERIC_EVIDENCE = {
    ANNOUNCED_PATTERN,
    r"\bcreat(?:e|es|ed|ing)\b",
    r"\bdevelop(?:s|ed|ing)?\b",
    r"\bproduc(?:e|es|ed)\b",
    r"\bequipment\b",
    r"\binfrastructure\b",
    r"\bcloud platform\b",
    r"\bapplication development\b",
    r"\bmarket-ready\b",
    r"\bprioriti[sz](?:e|es|ed|ing)\b",
    r"\bopen to\b",
    r"\brepresent(?:s|ed|ing)?\b",
    r"\bgrant call",
    r"\bthematic call",
    r"\bguided\b",
    r"\bconven",
    r"\bselect(?:ed|ion) by\b",
    r"\bheadquarter(?:s|ed)?\b",
    r"\bproviders?\b",
    r"\b(?:mit|weiter)?entwickel(?:t|n|te|ten)\b",
}
LABEL_ORDER = [
    "collaborative_leadership",
    "technology_transfer",
    "networking",
    "substitution",
    "collaboration_conflict_moderation",
]


def _blank_names(text: str, edge: dict) -> str:
    """`text` with the two endpoint names blanked out (see evidence_text)."""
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


def _specific_label(text: str, edge: dict | None = None) -> str:
    """First label (in LABEL_ORDER) with a specific evidence word in `text`."""
    # Being a founding/core member is a membership (networking), not founding.
    text = re.sub(r"\b(?:founding|core|charter)\s+(members?|partners?|mitglied\w*)", r"\1", text, flags=re.I)
    for label in LABEL_ORDER:
        patterns = [p for p in (_usable_patterns(label, edge) if edge else EVIDENCE_PATTERNS[label])
                    if p not in GENERIC_EVIDENCE]
        if has_pattern(patterns, text):
            return label
    return ""


def has_relation_evidence(edge: dict, alias_index: dict | None = None, category_index: dict | None = None) -> bool:
    """An evidence word in the sentence, or a stated position of a person at
    an organisation, or a unit named as part of its parent organisation."""
    return (has_real_evidence(edge)
            or affiliation_role(edge, alias_index, category_index) is not None
            or unit_of_parent(edge, alias_index, category_index))


def endpoints_represented(edge: dict, alias_index: dict | None = None, category_index: dict | None = None) -> bool:
    """Both endpoints occur in the sentence: by name or alias, by a shortened
    name (surname, initials, distinctive first word), or -- for at most one
    of them -- by a pronoun or definite description of the right kind
    ("he", "the company", "the funding round")."""
    if relation_phrase_links_actors(edge, alias_index):
        return True
    norm = normalize_for_sentence_match(edge.get("occurrence_sentence", ""))
    text = _plain_sentence(edge.get("occurrence_sentence", ""))
    src, tgt = edge.get("source_actor", ""), edge.get("target_actor", "")
    named = 0
    for name, other in ((src, tgt), (tgt, src)):
        if (actor_or_alias_in_sentence(name, norm, alias_index)
                or mention_spans(name, text, alias_index, category_index, other=other)):
            named += 1
            continue
        if is_person(name, category_index):
            anaphors = list(PERSON_ANAPHOR_RE.finditer(text))
        elif _category(name, category_index):
            anaphors = list(ORG_ANAPHOR_RE.finditer(text))
        else:
            anaphors = list(PERSON_ANAPHOR_RE.finditer(text)) + list(ORG_ANAPHOR_RE.finditer(text))
        # A third-person pronoun ("it", "they", "he") after a mention of the
        # other endpoint of the same kind most likely refers to that endpoint
        # ("Beta says what they offer"), so it cannot stand for this one.
        # Definite descriptions ("the company", "the round") and first-person
        # speakers ("we", "our") are not affected.
        if is_person(other, category_index) == is_person(name, category_index):
            spans = mention_spans(other, text, alias_index, category_index, other=name)
            if spans:
                first_other = min(sp[0] for sp in spans)
                anaphors = [m for m in anaphors
                            if m.start() < first_other or not THIRD_PERSON_PRONOUN_RE.fullmatch(m.group(0))]
        if not anaphors:
            return False
    return named >= 1


def should_drop(edge: dict, alias_index: dict | None = None, category_index: dict | None = None) -> bool:
    text = combined_text(edge)
    phrase = normalize_text(edge.get("interaction_phrase", ""))

    if not schema_ok(edge):
        return True

    if not actors_ok(edge):
        return True

    if not malformed_ok(edge):
        return True

    if has_pattern(DROP_TEXT_PATTERNS, text) or BYLINE_RE.search(edge.get("occurrence_sentence", "")):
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

    # The words between the two actors make them rivals, compared parties,
    # author and journal, speaker and venue, speaker and newspaper, or
    # parties of a relation a bill would only create. A stated position
    # ("said Jane Doe, director at Beta Lab") is a relation whatever else the
    # sentence says.
    if (non_relation_context(edge, alias_index, category_index)
            and not affiliation_role(edge, alias_index, category_index)):
        return True

    # Two items of one long enumeration that the sentence does not relate.
    if is_long_list_pair(edge, alias_index, category_index):
        return True

    evidence = has_relation_evidence(edge, alias_index, category_index)

    # Speech-only is not an interaction unless it also contains a stronger
    # action or names the speaker's position ("said Jane Doe, CEO of Beta").
    if has_pattern(LOW_VALUE_SPEECH_ONLY, text) and not evidence:
        return True

    # No relation word and no stated position: not a relation. (The label is
    # re-derived by infer_relation_label, so the LLM's label does not count.)
    if not evidence:
        return True

    list_collaboration_edge = re.search(
        r"\bcollaboration between\b|\bincluding:\s*\.\.\.",
        text,
        flags=re.I,
    )

    if not endpoints_represented(edge, alias_index, category_index) and not list_collaboration_edge:
        return True

    return False


def infer_relation_label(edge: dict, alias_index: dict | None = None,
                         category_index: dict | None = None) -> dict:
    """Set relation_label from the sentence.

    1. A person's position at an organisation: collaborative_leadership for
       founding, running or chairing it, networking for any other job or
       membership (affiliation_label). A unit and its parent: networking.
    2. Else the first specific evidence word, looked up in the interaction
       phrase, then between the two actors, then in the whole sentence.
       Generic words ("announced", "launched", "supports") do not decide.
    3. Else any evidence word in the sentence, as before.
    """
    role = affiliation_role(edge, alias_index, category_index)
    if role is not None:
        edge["relation_label"] = affiliation_label(role)
        edge["relation_label_confidence"] = "high"
        return edge
    if unit_of_parent(edge, alias_index, category_index):
        edge["relation_label"] = "networking"
        edge["relation_label_confidence"] = "high"
        return edge

    layout = pair_layout(edge, alias_index, category_index)
    texts = [_blank_names(normalize_text(edge.get("interaction_phrase", "")), edge)]
    if layout is not None:
        texts.append(layout["gap"])
    texts.append(evidence_text(edge))
    for text in texts:
        label = _specific_label(text, edge)
        if label:
            edge["relation_label"] = label
            edge["relation_label_confidence"] = "high"
            return edge

    text = evidence_text(edge)
    for label in LABEL_ORDER:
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


def clean_edges(raw_edges: list, alias_index: dict | None = None,
                category_index: dict | None = None) -> list[dict]:
    """3_interaction_results.json -> 4_edges.json, without file I/O."""
    cleaned = []

    for edge in raw_edges:
        if not isinstance(edge, dict):
            continue

        edge = clean_edge_fields(edge)

        edge["interaction_phrase"] = clean_phrase(edge.get("interaction_phrase", ""))
        edge["occurrence_sentence"] = normalize_text(edge.get("occurrence_sentence", ""))

        if should_drop(edge, alias_index, category_index):
            continue

        edge = infer_relation_label(edge, alias_index, category_index)

        if should_drop(edge, alias_index, category_index):
            continue

        cleaned.append(edge)

    return dedupe_edges(cleaned)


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

    cleaned = clean_edges(raw_edges, alias_index, category_index)

    # Edges that verify_edges.py checked and rejected earlier stay out.
    n_rules = len(cleaned)
    cleaned = apply_verdicts(cleaned, load_verdict_file(OUTPUT_JSON.parent)["verdicts"])
    if len(cleaned) < n_rules:
        print(f"Dropped {n_rules - len(cleaned)} edges rejected by the edge check ({VERDICTS_FILE}).")

    OUTPUT_JSON.write_text(
        json.dumps(cleaned, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print(f"Saved {OUTPUT_JSON} with {len(cleaned)} cleaned interactions.")


if __name__ == "__main__":
    main()