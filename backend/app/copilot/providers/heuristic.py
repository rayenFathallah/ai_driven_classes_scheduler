"""
Offline parser for the common request shapes in French, English, Arabic and Tunisian
Derja. It is the fallback when no language model is configured or reachable. It is
deliberately conservative: anything it is not sure about becomes a question.
"""

from __future__ import annotations

import re
import unicodedata

from app.copilot.schema import CopilotContext, Draft, DraftOperation


def simplify(text: str) -> str:
    """Lowercase, strip Latin accents and Arabic diacritics, unify Arabic letters."""
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.translate(str.maketrans({"ٱ": "ا", "ة": "ه", "ى": "ي", "ـ": None, "’": "'"}))
    text = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    return re.sub(r"\s+", " ", text).strip()


def _words(*alternatives: str) -> re.Pattern:
    joined = "|".join(simplify(a) for a in alternatives)
    return re.compile(rf"(?<![^\W\d_])(?:{joined})(?![^\W\d_])")


# Arabic words often carry prefixes (و, ال, لل), so they are matched as substrings.
DAYS = {
    1: (_words("monday", "mon", "lundi", "lun", "ethnin", "ithnin", "thnin", "tnin"), ("اثنين", "اثنبن")),
    2: (_words("tuesday", "tue", "tues", "mardi", "tlata", "thleth?a", "tleta", "thlatha"), ("ثلاثا", "تلات")),
    3: (_words("wednesday", "wed", "mercredi", "mer", "l?arb[3']?a", "erb[3']a"), ("اربعا", "لربعا")),
    4: (_words("thursday", "thu", "thur", "jeudi", "jeu", "[kx]h?mis", "5mis"), ("خميس",)),
    5: (_words("friday", "fri", "vendredi", "ven", "jom[3']a", "jem[3']a", "jomaa"), ("جمعه",)),
    6: (_words("saturday", "sat", "samedi", "sam", "sebt", "sibt"), ("سبت",)),
}

NEGATIVE = _words(
    "block(?:ed|er|ez)?", "bloque[rz]?", "can'?t", "cannot", "can not", "not available", "unavailable", "no",
    "not", "never", "avoid", "off", "ne peut pas", "peut pas", "pas disponible", "pas dispo", "indisponible",
    "absent", "eviter", "evite[rz]?", "pas de", "jamais", "interdit", "sans", "libre", "ma ?ynajem(?:ch)?",
    "ma ?tnajem(?:ch)?", "ma ?ynajmch", "ma ?yji(?:ch)?", "ma ?ykhdem(?:ch)?", "mouch", "mich", "blech", "bla",
)
NEGATIVE_AR = ("ما ينجم", "ماينجم", "ما تنجم", "ما يجي", "مايجي", "غير متاح", "غير متوفر", "ما يقري",
               "ممنوع", "بلاش", "موش", "مش", "لا يمكن", "لا يستطيع", "راحه", "غايب")
SOFT = _words("prefer(?:s|ably)?", "prefere[nr]?z?", "preference", "ideally", "if possible", "si possible",
              "de preference", "avoid", "eviter", "evite[rz]?", "souhaite", "aimerait", "y7eb", "yheb",
              "yfadhel", "ken inajem")
SOFT_AR = ("يفضل", "تفضيل", "ان امكن", "كان ينجم", "يحبذ", "تجنب")

HOUR = r"(\d{1,2})(?:\s*(?:h|:|heures?\b|س)\s*(\d{2})?)?\s*(am|pm)?"


def _time(hour: str, minute: str | None, suffix: str | None) -> str | None:
    h, m = int(hour), int(minute or 0)
    if suffix == "pm" and h < 12:
        h += 12
    elif suffix != "am" and 1 <= h <= 6:
        h += 12  # "after 4" in a school means 16:00
    if h > 23 or m > 59:
        return None
    return f"{h:02d}:{m:02d}"


def find_days(text: str) -> list[int]:
    return sorted(day for day, (latin, arabic) in DAYS.items()
                  if latin.search(text) or any(simplify(a) in text for a in arabic))


def find_window(text: str) -> tuple[str | None, str | None]:
    between = re.search(
        rf"(?:(?:from|de|between|entre|men|mel|من)\s+)?\b{HOUR}\s*(?:-|–|to\b|a\b|à|and\b|et\b|jusqu'?a|until|"
        rf"lel|l\b|لل?|الي|حتي)\s*{HOUR}", text)
    if between:
        first = _time(*between.group(1, 2, 3))
        second = _time(*between.group(4, 5, 6))
        marked = re.search(r"h|:|am|pm|س|from|de |between|entre|men |mel |من", between.group(0))
        if marked and first and second and first < second:
            return first, second
    after = re.search(rf"(?:\bafter|\bapres|\bfrom|\ba partir de|\bb3d|\bba3d|بعد|ابتداء من)\s+(?:les |el )?{HOUR}",
                      text)
    if after:
        return _time(*after.group(1, 2, 3)), None
    before = re.search(rf"(?:\bbefore|\bavant|\buntil|\bjusqu'?a|\b9bal|\bkbal|\bqbal|قبل)\s+(?:les |el )?{HOUR}",
                       text)
    if before:
        return None, _time(*before.group(1, 2, 3))
    if re.search(r"\b(?:afternoon|apres[- ]midi|3chiya|l3achiya|3achiya)\b|عشيه|بعد الظهر|المساء", text):
        return "12:00", None
    if re.search(r"\b(?:morning|matin(?:ee)?|sbe7|sbah|s?sbeh)\b|الصباح|صباح|الصبح", text):
        return None, "12:00"
    return None, None


def _contains(text: str, name: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(simplify(name))}(?!\w)", text))


def find_target(text: str, context: CopilotContext) -> tuple[str, str] | None:
    """(target_type, target) for the most specific thing the text names."""
    for teacher in sorted(context.teachers, key=lambda t: -len(t["name"])):
        if _contains(text, teacher["name"]):
            return "TEACHER", teacher["code"] or teacher["name"]
    number = re.search(r"(?:teacher|prof(?:esseur)?|enseignant|ostedh|الاستاذ|استاذ)?\s*(?:#|n°\s*)\s*(\d+)", text) \
        or re.search(r"\b(?:teacher|prof(?:esseur)?|enseignant)\s+(\d+)\b", text)
    if number:
        return "TEACHER", f"#{number.group(1)}"
    for teacher in context.teachers:
        if teacher["code"] and _contains(text, teacher["code"]):
            return "TEACHER", teacher["code"]
    # A surname alone; the resolver asks which one if several teachers share it.
    for teacher in context.teachers:
        parts = teacher["name"].split()
        for part in (" ".join(parts[1:]), parts[-1] if parts else ""):
            if len(part) >= 4 and _contains(text, part):
                return "TEACHER", part
    for kind, names in (("CLASS", context.classes), ("ROOM", [r["name"] for r in context.rooms])):
        for name in sorted(names, key=len, reverse=True):
            if _contains(text, name):
                return kind, name
    # A lab phrase such as "labo SVT" names the room type even when SVT is a subject.
    for room_type, pattern in (
        ("LAB_PHYSICS", r"\blabo(?:ratoire)?s? (?:de )?(?:sciences )?physiques?\b|\bphysics labs?\b"),
        ("LAB_INFO", r"\b(?:labos?|salles?) (?:d')?info(?:rmatique)?\b|\bcomputer (?:science )?labs?\b"),
        ("LAB_SCIENCE", r"\blabo(?:ratoire)?s? (?:de )?(?:svt|sciences?)\b|\bscience labs?\b"),
        ("LAB_TECH", r"\blabo(?:ratoire)?s? (?:de )?(?:tech|techno|technologie|techniques?)\b"
                     r"|\b(?:tech|technical|technology) labs?\b"),
    ):
        if re.search(pattern, text):
            return "ROOM_TYPE", room_type
    for name in sorted(context.subjects, key=len, reverse=True):
        if _contains(text, name):
            return "SUBJECT", name
    if re.search(r"\b(?:gym|gymnase|sport)\b|الرياضه", text):
        return "ROOM_TYPE", "GYM"
    unknown = re.search(r"\b(?:mr|mme|m\.|mrs|ms|madame|monsieur|si|prof)\.?\s+([a-z][a-z' -]{2,30}?)"
                        r"(?=\s+(?:can|cannot|ne\b|ma\b|is\b|est\b|on\b|le\b|pas\b)|[,.]|$)", text)
    if unknown:
        return "TEACHER", unknown.group(1).strip()
    return None


def _generic_scope(text: str) -> str | None:
    if re.search(r"\b(?:teachers|profs|professeurs|enseignants)\b|الاساتذه", text):
        return "TEACHER"
    if re.search(r"\b(?:classes|students|eleves|pupils)\b|التلاميذ|الاقسام", text):
        return "CLASS"
    return None


class HeuristicProvider:
    name = "offline-parser"

    def parse(self, text: str, context: CopilotContext) -> Draft:
        operations, questions = [], []
        for sentence in re.split(r"[\n;]+|(?<=[a-z؀-ۿ])[.!?]\s+(?=\S)", text):
            if not sentence.strip():
                continue
            operation, question = self._sentence(simplify(sentence), context)
            if operation:
                operations.append(operation)
            if question:
                questions.append(f"“{sentence.strip()}”: {question}")
        return Draft(operations=operations, clarification=" ".join(questions))

    def _sentence(self, text: str, context: CopilotContext) -> tuple[DraftOperation | None, str]:
        found = find_target(text, context)
        soft = bool(SOFT.search(text)) or any(simplify(w) in text for w in SOFT_AR)
        generic = _generic_scope(text)

        consecutive = re.search(r"(\d+)\s*(?:h(?:eures?|ours?)?|slots?|seances?|ساعات|ساعه|swaya3)?\s*"
                                r"(?:consecutive?s?|d'affilee|de suite|in a row|back[- ]to[- ]back|متتاليه|wra ba3dhom)",
                                text)
        daily = re.search(r"(\d+)\s*(?:h(?:eures?|ours?)?|slots?|ساعات|ساعه|swaya3)\s*"
                          r"(?:max(?:imum)?\s*)?(?:per day|a day|each day|par jour|/ ?jour|/ ?day|في اليوم|فاليوم|"
                          r"fel nhar|fi nhar)", text)
        limit = consecutive or daily
        if limit:
            if found and found[0] in ("TEACHER", "CLASS"):
                target_type, target = found
            elif generic:
                target_type, target = generic, None
            else:
                return None, "which teacher or class does this limit apply to?"
            return DraftOperation(
                action="ADD_RULE", rule_type="MAX_CONSECUTIVE" if consecutive else "MAX_DAILY_SLOTS",
                target_type=target_type, target=target, max_slots=int(limit.group(1)), is_hard=not soft), ""

        days = find_days(text)
        start, end = find_window(text)
        free = re.search(r"\b(?:(\d+|one|two|une?|deux)\s+)?(?:free days?|days? off|journees? libres?|"
                         r"jours? (?:libres?|de repos|off)|nhar (?:rte7|raha|off|libre))|(?:يوم|نهار) (?:راحه|فارغ)",
                         text)
        if free and not days:
            if not found or found[0] != "TEACHER":
                return None, "which teacher should get the free day?"
            amount = free.group(1) or "1"
            count = {"one": 1, "un": 1, "une": 1, "two": 2, "deux": 2}.get(amount) or int(amount)
            return DraftOperation(action="ADD_RULE", rule_type="MIN_FREE_DAYS", target_type="TEACHER",
                                  target=found[1], days_count=count, is_hard=not soft), ""

        if not days and not start and not end:
            return None, "I could not find a day, a time or a limit in this request."
        negative = bool(NEGATIVE.search(text)) or any(simplify(w) in text for w in NEGATIVE_AR)
        if not negative and not soft:
            return None, "should this time be blocked? Say what must not happen (e.g. “cannot teach Tuesday 8h-10h”)."
        if not found:
            if re.search(r"\b(?:everyone|all|toute? l'?ecole|tout le monde|personne|aucun cours)\b|الكل", text):
                found = ("ALL", None)
            else:
                return None, "who or what should be blocked (a teacher, class, room or subject)?"
        return DraftOperation(
            action="ADD_RULE", rule_type="BLOCK_TIME", target_type=found[0], target=found[1], days=days,
            start_time=start, end_time=end, is_hard=not soft or found[0] == "ROOM"), ""
