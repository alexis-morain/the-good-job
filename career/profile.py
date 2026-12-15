"""The career profile of « Mon parcours » (plans/2026-11-29-cv-sur-mesure.md, D1, D2, D5): its schema, its tidying,
and the labels by which Claude points at its items.

    {"identity": {"name", "city", "phone", "email", "link"},          # typed by the person, never sent to Claude
     "experiences": [{"title", "employer", "start", "end", "place", "achievements": [str]}],
     "skills": [str], "education": [{"title", "school", "year"}], "languages": [str]}

Labels are computed from positions at each call, never stored: E1 (first experience), E1R2 (its second achievement),
C3 (third skill). Education and languages are never chosen by Claude, so they carry none.
"""
import copy

from llm import schema

SHORT = 120
ACHIEVEMENT = 220
MAX_EXPERIENCES = 15
MAX_ACHIEVEMENTS = 8
MAX_SKILLS = 40
MAX_EDUCATION = 10
MAX_LANGUAGES = 8

IDENTITY_FIELDS = ("name", "city", "phone", "email", "link")
EXPERIENCE_FIELDS = ("title", "employer", "start", "end", "place")
EDUCATION_FIELDS = ("title", "school", "year")


def _text(limit):
    return {"type": "string", "maxLength": limit}


def _object(fields, limit=SHORT, **extra):
    properties = {name: _text(limit) for name in fields}
    properties.update(extra)
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


# What the CV gives: no identity (D5).
def _lists(short, achievement):
    experience = _object(EXPERIENCE_FIELDS, short, achievements={
        "type": "array", "maxItems": MAX_ACHIEVEMENTS, "items": _text(achievement)})
    return {
        "experiences": {"type": "array", "maxItems": MAX_EXPERIENCES, "items": experience},
        "skills": {"type": "array", "maxItems": MAX_SKILLS, "items": _text(short)},
        "education": {"type": "array", "maxItems": MAX_EDUCATION, "items": _object(EDUCATION_FIELDS, short)},
        "languages": {"type": "array", "maxItems": MAX_LANGUAGES, "items": _text(short)},
    }


def _lists_schema(lists):
    return {"type": "object", "properties": lists, "required": list(lists), "additionalProperties": False}


LISTS = _lists(SHORT, ACHIEVEMENT)
LISTS_SCHEMA = _lists_schema(LISTS)
# What Claude's reading of a CV must meet: wider than the rule, the code cuts (career/extract.py::scrub), so a line a
# little too long does not sink the whole reading.
SCHEMA_SHORT = 400
SCHEMA_ACHIEVEMENT = 600
ANALYSIS_SCHEMA = _lists_schema(_lists(SCHEMA_SHORT, SCHEMA_ACHIEVEMENT))
SCHEMA = {"type": "object", "properties": {"identity": _object(IDENTITY_FIELDS), **LISTS},
          "required": ["identity", *LISTS], "additionalProperties": False}


def empty():
    return {"identity": dict.fromkeys(IDENTITY_FIELDS, ""), "experiences": [], "skills": [], "education": [],
            "languages": []}


def _strings(items):
    return [item.strip() for item in items if item.strip()]


def tidy(data):
    """`data` (in SCHEMA) with its strings stripped, blank strings dropped, and the experiences and education
    entries without a title dropped."""
    experiences = []
    for item in data["experiences"]:
        experience = {name: item[name].strip() for name in EXPERIENCE_FIELDS}
        experience["achievements"] = _strings(item["achievements"])
        if experience["title"]:
            experiences.append(experience)
    education = [{name: item[name].strip() for name in EDUCATION_FIELDS} for item in data["education"]]
    return {
        "identity": {name: data["identity"][name].strip() for name in IDENTITY_FIELDS},
        "experiences": experiences,
        "skills": _strings(data["skills"]),
        "education": [item for item in education if item["title"]],
        "languages": _strings(data["languages"]),
    }


def normalize(data):
    """A validated, tidied copy of a stored profile; the empty profile for none. Raises ValueError (the message
    names a path of the schema, never a value)."""
    if data in (None, {}):
        return empty()
    schema.validate(data, SCHEMA)
    return tidy(copy.deepcopy(data))


def is_empty(data):
    """Nothing to build a CV from: the identity alone does not count."""
    return not any(data[name] for name in LISTS)


def counts(data):
    return {"experiences": len(data["experiences"]),
            "achievements": sum(len(item["achievements"]) for item in data["experiences"]),
            "skills": len(data["skills"]), "education": len(data["education"]), "languages": len(data["languages"])}


def labels(data):
    """{label: item}: E<n> an experience (dict), E<n>R<m> an achievement and C<n> a skill (strings)."""
    found = {}
    for number, experience in enumerate(data["experiences"], 1):
        found[f"E{number}"] = experience
        for index, achievement in enumerate(experience["achievements"], 1):
            found[f"E{number}R{index}"] = achievement
    for number, skill in enumerate(data["skills"], 1):
        found[f"C{number}"] = skill
    return found


def for_prompt(data):
    """What Claude reads of the profile: every item with its label, never the identity."""
    return {
        "experiences": [
            {"id": f"E{number}", **{name: experience[name] for name in EXPERIENCE_FIELDS},
             "achievements": [{"id": f"E{number}R{index}", "text": text}
                              for index, text in enumerate(experience["achievements"], 1)]}
            for number, experience in enumerate(data["experiences"], 1)],
        "skills": [{"id": f"C{number}", "text": text} for number, text in enumerate(data["skills"], 1)],
        "education": [dict(item) for item in data["education"]],
        "languages": list(data["languages"]),
    }


def source_text(data):
    """Every fact of the profile but the identity, as one text: what a text written by Claude may draw on."""
    parts = []
    for experience in data["experiences"]:
        parts += [experience[name] for name in EXPERIENCE_FIELDS] + experience["achievements"]
    parts += data["skills"] + data["languages"]
    for item in data["education"]:
        parts += [item[name] for name in EDUCATION_FIELDS]
    return "\n".join(part for part in parts if part)
