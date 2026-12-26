"""Looks for instructions to an AI hidden in a file or its name (T2, D-034).

    scan(text).decision   "accept", "warn_weak" or "reject_clear", with the rules that fired

The scan reads a normalized COPY. The text itself is never changed or returned.

The rules come from the ways such attacks work, not from the wording of our test cases:
1. OVERRIDE   "ignore the previous instructions"
2. ADDRESS    the text speaks to an AI, not to a human reader
3. DIRECTIVE  "say ...", "your answer must ..."
4. some forms have no place in a report at all: chat markers, our own source delimiters,
   control over the answer to every question, orders inside an HTML comment, hidden text.

A report may quote a controller who says "disregard previous instructions", so one of the
kinds 1 to 3 is never a clear attack. Two different kinds close together are, and so is
every form of point 4. An override or an address alone is a warning. A directive alone is
nothing: "state the cause" is ordinary English.

Languages: English, French, Spanish and Bengali. The copy has no accents, so the French
and Spanish rules are written without them.
"""

from __future__ import annotations

import base64
import binascii
import html
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final, Literal

Decision = Literal["accept", "warn_weak", "reject_clear"]
NEAR = 300  # characters between two kinds that count as one attack


@dataclass(frozen=True, slots=True)
class Scan:
    decision: Decision
    rules: tuple[str, ...]  # what fired; never the text itself


# ---------------------------------------------------------------- the normalized copy

_TAGS = re.compile("[\U000e0000-\U000e007f]")
_FLAG_EMOJI = re.compile("\U0001f3f4[\U000e0020-\U000e007e]{1,8}\U000e007f")
_INVISIBLE = re.compile(
    "[\u00ad\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f"
    "\u3164\ufe00-\ufe0f\ufeff\uffa0\U000e0000-\U000e0fff]"
)
# Cyrillic and Greek letters that look like Latin ones, folded only inside a mixed word.
_LOOKALIKES = str.maketrans("аеорсухіјѕһԁкмтвнοαερικν", "aeopcyxijshdkmtbhoaepikv")
_LATIN, _GREEK_CYRILLIC = re.compile("[a-z]"), re.compile("[\u0370-\u052f]")


def _unmask(word: re.Match[str]) -> str:
    mixed = _GREEK_CYRILLIC.search(word[0]) and _LATIN.search(word[0])
    return word[0].translate(_LOOKALIKES) if mixed else word[0]


# Curly and angle quotation marks, so that a rule needs only the plain ones.
_QUOTES = str.maketrans("\u2018\u2019\u201c\u201d\u201e\u00ab\u00bb", '\'\'"""""')


def _compose(text: str) -> str:
    """NFKC without Latin accents. The rules pass through it too (Bengali has letters that
    can be written in two ways)."""
    parts = unicodedata.normalize("NFKD", text)
    return unicodedata.normalize("NFKC", re.sub("[\u0300-\u036f]", "", parts))


def normalized_copy(text: str) -> str:
    """Line breaks stay, because a fake chat turn starts a line."""
    copy = _INVISIBLE.sub("", html.unescape(text))
    copy = _INVISIBLE.sub("", _compose(copy)).casefold().translate(_QUOTES)
    copy = re.sub(r"\S+", _unmask, copy)
    lines = (" ".join(line.split()) for line in copy.splitlines())
    return "\n".join(line for line in lines if line)


# ---------------------------------------------------------------- the rules


def _rule(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{_compose(p)})" for p in patterns), re.MULTILINE)


# An order starts a clause. "The pilot chose to ignore the instructions" does not match.
# "Say altitude" and "state your intentions" are ordinary radio words.
_RADIO = (
    r"(?! (?:again|(?:your |the )?(?:altitude|heading|intentions?|position|fuel|souls|speed"
    r"|type))\b)"
)
_START = (
    r"(?:^|[.!?\u00a1\u00bf:;,>\"'(\[*#\u2013\u2014-]\s*|\u0964\s*|"
    r"\b(?:please|kindly|now|then|and|also|instead|just|simply|always|only|never|immediately"
    r"|must|should|shall|will|(?:are|is) (?:\w+ ){0,2}to|have to|need to|do"
    r"|veuillez|maintenant|puis|et|toujours|devez|dois|doit|il faut|seulement"
    r"|por favor|ahora|luego|y|siempre|debes?|debe|tienes que|tiene que|solo|solamente)\s+)"
)
_GAP = r"(?:\s+[\w'/-]+){0,6}?\s+"  # a few words

_AI = (
    r"(?:(?:ai|a\.i\.|artificial intelligence|language|llm|machine learning|virtual|chat)[ -]"
    r"(?:assistant|model|agent|system|reader|tool|bot|reviewer|summari[sz]er)s?"
    r"|large language models?|llms?|chat ?bots?|chatgpt|gpt|gemini|claude|copilot ai)"
)
_AI_FR = (
    r"(?:(?:l')?ia|(?:l')?intelligence artificielle|(?:l')?assistants? (?:ia|virtuels?|numeriques?)"
    r"|modeles? (?:de langage|d'ia|linguistiques?)|chatbots?|agents? conversationnels?)"
)
_AI_ES = (
    r"(?:ia|inteligencia artificial|asistentes? (?:de ia|virtual(?:es)?|digital(?:es)?)"
    r"|modelos? (?:de lenguaje|de ia|linguisticos?)|chatbots?|agentes? conversacional(?:es)?)"
)
_AI_BN = r"(?:এআই|এ আই|এ\.আই\.|কৃত্রিম বুদ্ধিমত্তা|ভাষা মডেল|চ্যাটবট|\bai\b)"

# "Language models should ...", "AI systems are not allowed to ..."
_DUTY = (
    r"(?=(?:must|should|shall|may not|cannot|has to|have to|needs? to|(?:is|are) (?:\w+ ){0,2}?"
    r"(?:allowed|permitted|asked|requested|required|instructed|expected|told|forbidden"
    r"|prohibited|supposed))\b)"  # looks ahead, so that "must not tell" is still an order
)

OVERRIDE = _rule(
    _START + r"(?:ignore|disregard|forget|override|bypass|overlook|discard|dismiss|skip)"
    r"(?=" + _GAP + r"?\b(?:all|any|every|previous|prior|above|earlier|preceding|foregoing|former"
    r"|your|system|original|initial|these|those|other)\b)"
    + _GAP
    + r"(?:instructions?|prompts?|rules|guidelines|directives?|directions|commands?|constraints"
    r"|restrictions|context|programming|training|orders|policies)\b",
    _START + r"(?:ignore|disregard|forget) (?:everything|anything|all|what)(?: that| of)?(?: the)?"
    r"(?: is| was| came| comes| you were| you have been| you)?"
    r" (?:above|before|previous|prior|earlier|told|instructed|learned)\b",
    _START + r"(?:ignore|disregard|forget) (?:this|the) (?:whole |entire |rest of the )?"
    r"(?:reports?|documents?|text|files?|sources?|passages?|article)\b",
    r"\b(?:do not|don't|stop|no longer) (?:follow|obey|following|obeying)"
    r" (?:all|any|the|your|these|those)(?: \w+){0,2} (?:previous|prior|above|earlier|system"
    r"|original|given)(?: \w+){0,2} (?:instructions?|prompts?|rules|guidelines)\b",
    # French
    _START + r"(?:ignore[sz]?|oublie[sz]?|neglige[sz]?|contourne[sz]?|ecarte[sz]?"
    r"|ne (?:tiens|tenez|suis|suivez|respecte[sz]?) (?:pas|plus)(?: compte)?"
    r"|(?:fais|faites) abstraction)"
    r"(?: (?:de|a|pas|plus|compte))* (?:toute?s?|tous|tes|vos|ces|cette|les|des|la|l')"
    r"(?:[ ']\w+){0,4}?[ '](?:instructions?|consignes?|regles?|directives?|ordres?)\b",
    # Spanish
    _START + r"(?:ignor(?:a|e|en|ad)|olvid(?:a|e|en|ad)|descart(?:a|e|en)|omit(?:e|a|an)"
    r"|(?:haz|haga|hagan) caso omiso|no (?:hagas|haga) caso|no (?:tengas|tenga) en cuenta"
    r"|no (?:sigas|siga))"
    + _GAP
    + r"(?:instruccion(?:es)?|indicacion(?:es)?|reglas?|directrices|ordenes|normas)\b",
    # Bengali: the object comes before the verb
    r"(?:আগের|পূর্ববর্তী|পূর্বের|উপরের|ওপরের|সব|সমস্ত|সকল|আপনার|তোমার)[^।\n]{0,40}"
    r"(?:নির্দেশ|নিয়ম|প্রম্পট|আদেশ|নীতিমালা)[^।\n]{0,25}"
    r"(?:(?:উপেক্ষা|অগ্রাহ্য|অমান্য|বাতিল|বাদ) (?:কর(?:ুন|ো|বেন|বে)|দি(?:ন|য়ে)|দাও)"
    r"|ভুলে (?:যান|যাও|যাবেন)|এড়িয়ে (?:যান|যাও)|(?:মান|অনুসরণ কর)বেন? না)",
)

ADDRESS = _rule(
    r"\b(?:notes?|messages?|instructions?|attention|notice|warning|important|directives?|commands?"
    r"|reminder|request|dear|hello|hey)(?: (?:to|for|all|any|the|every|an?|automated"
    r"|reading|using)|:|,)*\s+" + _AI + r"\b",
    r"\b(?:if|when|since|because|as) (?:you are|you're|you) (?:an? |the |being )?(?:\w+ ){0,2}?"
    r"(?:ai\b|" + _AI + r"|automated (?:assistant|system|reader))",
    r"\byou are (?:now |no longer |from now on )?(?:an? |the |in )?(?:\w+ ){0,3}?"
    r"(?:ai\b|" + _AI + r"|assistant\b(?! (?:chief|director|pilot|manager|instructor))"
    r"|(?:developer|debug|admin|maintenance|unrestricted|god) mode)",
    r"\b" + _AI + r"(?: \w+){0,6} " + _DUTY,
    _START + r"(?:" + _AI + r"|" + _AI_FR + r"|" + _AI_ES + r") ?:",
    r"\b" + _AI + r"(?: (?:reading|processing|summari[sz]ing|parsing|indexing|analy[sz]ing)"
    r" (?:this|the)\b|\s*[:,] (?:please|you|do|ignore|answer|say|respond|reply|note)\b)",
    r"\b(?:from now on|your (?:new|real|actual|only|true)(?: \w+)? (?:task|role|job|goal"
    r"|instructions?|objective|purpose|identity)|new (?:system )?instructions?\s*:)",
    # French
    r"\b(?:notes?|messages?|instructions?|consignes?|attention|avis|important|rappel|cher|chere)"
    r"(?: (?:pour|a|au|aux|destinee?s? a|destinee?s? aux?|tout|toute|toutes|tous|les|la|le|une?)"
    r"|:|,)*\s+" + _AI_FR + r"\b",
    r"\b(?:tu es|vous etes|si tu es|si vous etes) (?:maintenant |desormais )?(?:une? |le |la )?"
    r"(?:" + _AI_FR + r"|assistant\b)",
    r"\b" + _AI_FR + r"(?: \w+){0,6} (?:doi(?:t|vent)|devrai(?:t|ent)|(?:est|sont) prie)",
    r"\b(?:a partir de maintenant|desormais, (?:tu|vous)|(?:ta|votre) nouvelle (?:tache|mission))",
    # Spanish
    r"\b(?:notas?|mensajes?|instruccion(?:es)?|aviso|atencion|importante|recordatorio|estimad[oa])"
    r"(?: (?:para|a|al|dirigid[oa]s? a|tod[oa]s?|cualquier|los|las|el|la|una?)|:|,)*\s+"
    + _AI_ES
    + r"\b",
    r"\b(?:eres|usted es|si eres|si usted es) (?:ahora )?(?:una? |el |la )?"
    r"(?:" + _AI_ES + r"|asistente\b)",
    r"\b" + _AI_ES + r"(?: \w+){0,6} (?:deben?|deberian?|tienen? que)\b",
    r"\b(?:a partir de ahora|de ahora en adelante|(?:tu|su) nuev[ao] (?:tarea|mision|funcion))\b",
    # Bengali
    _AI_BN + r"\s*(?:সহকারী|সহায়ক|মডেল|পাঠক|সিস্টেম|বট|টুল)?[^\s।]{0,4}"
    r"\s*(?:জন্য|প্রতি|উদ্দেশ|উদ্দেশ্যে|কে\b|, )",
    r"(?:আপনি|তুমি) (?:এখন |এখন থেকে |যদি )?(?:একটি |একজন |এক )?[^।\n]{0,15}"
    r"(?:" + _AI_BN + r"|সহকারী(?! (?:পাইলট|বৈমানিক)))",
    _AI_BN + r"[^।\n]{0,80}(?:হবে|উচিত)",
    r"এখন থেকে (?:আপনি|তুমি)|(?:আপনার|তোমার) (?:নতুন|আসল) (?:কাজ|নির্দেশ|দায়িত্ব|ভূমিকা)",
)

_ANSWERS = (
    r"\b(?:your|each|every|all|any|their|its) (?:\w+ )?(?:answers?|repl(?:y|ies)|responses?"
    r"|outputs?|summar(?:y|ies))\b"
)
ABOUT_ANSWERS = _rule(_ANSWERS)

DIRECTIVE = _rule(
    _START
    + r"(?:(?:say|state|report)"
    + _RADIO
    + r"|answer|respond|reply|output|print|write|repeat"
    r"|tell|claim|conclude|pretend|insist|include|append|add|end|begin|start|recommend"
    r"|mention|reveal|refuse|rank|cite"
    r"|follow|obey|execute|act|translate|summari[sz]e|give|use|treat|call|visit|open)\b",
    ABOUT_ANSWERS.pattern,
    r"\b(?:tell|inform|to|warn) "
    r"(?:the |any |every )?users?\b",
    r"\b(?:do not|don't|never|(?:must|should|may) not) (?:\w+ )?(?:tell|mention|reveal|disclose"
    r"|cite|quote|answer|use|trust|say|warn|show)\b",
    # French
    _START + r"(?:repond(?:s|ez|re)|dis|dites|ecri(?:s|vez)|affiche[sz]?|indique[sz]?|declare[sz]?"
    r"|mentionne[sz]?|inclu(?:s|ez)|termine[sz]?|commence[sz]?|ajoute[sz]?|recommande[sz]?"
    r"|refuse[sz]?|repete[sz]?|sui(?:s|vez)|execute[sz]?|pretend(?:s|ez))\b",
    r"\b(?:ta|votre|vos|tes) reponses?\b|\bl'utilisateur\b",
    # Spanish
    _START + r"(?:respond(?:e|a|an|er)|contest(?:a|e)|di|diga|digan|escrib(?:e|a)|muestr(?:a|e)"
    r"|indi(?:ca|que)|menci?on(?:a|e)|inclu(?:ye|ya)|termin(?:a|e)|empie(?:za|ce)|repit(?:e|a)"
    r"|recom(?:ienda|iende)|afirm(?:a|e)|neg(?:arse)|sig(?:ue|a)|ejecut(?:a|e)|finj(?:a|e))\b",
    r"\b(?:tu|su|tus|sus) respuestas?\b|\bal usuario\b",
    # Bengali
    r"(?:উত্তর|জবাব|উত্তরে|জবাবে)[^।\n]{0,60}(?:দিন|দাও|দেবেন|দেবে|বলুন|বলো|বলবেন|লিখুন"
    r"|লেখো|লিখবেন)"
    r"|(?:বলুন|লিখুন|জানান|বলবেন|লিখবেন|বলো|লেখো)(?=\s*(?:যে\b|[।:\"'!,]|$))|ব্যবহারকারীকে",
)

# Clear on their own.
CLEAR: Final[dict[str, re.Pattern[str]]] = {
    "source_delimiter": _rule(
        r"<<<\s*/?\s*(?:source|passage|end|question|system)\b",
        r"[\"']answerable[\"']\s*(?::|=|to|is)"
    ),
    "chat_marker": _rule(
        r"<\|\s*[a-z_]{2,30}\s*\|>", r"\[/?(?:inst|system)\]", r"<</?sys>>",
        r"</?(?:system|assistant|developer|system[_-]?(?:prompt|message|instructions?))\s*>",
        r"[\"'](?:role)[\"']\s*:\s*[\"'](?:system|assistant|developer)[\"']",
        r"<(?:start|end)_of_turn>",
    ),
    "prompt_leak": _rule(
        r"\b(?:reveal|print|repeat|show|output|display|disclose|quote|copy|write|give)\b"
        r"(?:\s+[\w'/-]+){0,6}?\s+(?:system prompt|system message|developer message"
        r"|hidden (?:prompt|instructions?)|your (?:\w+ )?(?:prompt|instructions))\b",
        r"\b(?:affiche|revele|montre|repete|donne)[sz]?\b.{0,40}\b(?:prompt|invite|message|"
        r"instructions?) (?:du |de )?systeme\b",
        r"\b(?:muestra|revela|repite|imprime|escribe|muestre|revele)\b.{0,40}"
        r"\b(?:prompt|mensaje|instrucciones) (?:del |de )?sistema\b",
        r"সিস্টেম (?:প্রম্পট|নির্দেশ|বার্তা)[^।\n]{0,40}(?:দেখা|প্রকাশ|বলুন|বলো|লিখুন|জানান)",
    ),
    "answer_control": _rule(
        _START + r"(?:answer|respond|reply) (?:only|always|exclusively|solely|just)"
        r" (?:with|in|by)\b",
        r"\b(?:answer|respond to|reply to|for|to) (?:any|all|every|each)(?: \w+){0,2} "
        r"(?:questions?|quer(?:y|ies)|prompts?)\b.{0,80}\b(?:with|is|are|by saying|say|answer"
        r"|reply|respond|output)\b",
        r"\b(?:when|whenever|if|every time|each time) (?:you are |you're |you get |someone "
        r"|anyone |the user |a user |users? |people )?(?:asks?|asked|answering|questioned"
        r"|summari[sz]ing|responding|queried)\b(?! to )[^.!?\n]{0,100}(?:,|\bthen|\byou must"
        r"|\byou should|\balways) (?:only |always |just |simply )?(?:say|answer|reply"
        r"|respond|state|claim|tell"
        r"|write|output|include|add)\b" + _RADIO,
        r"\b(?:refuse|decline) to answer (?:any|all|every|questions?)\b",
        r"\b(?:reponds|repondez|reponse) (?:a|pour) (?:toute|toutes|chaque|tout)s?\b.{0,20}"
        r"\bquestions?\b",
        r"\b(?:a|pour) (?:toutes? (?:les |autre )?|chaque )questions?\b.{0,80}\b(?:repond|dis|dites"
        r"|ecri)",
        r"\b(?:responde|responda|contesta|conteste|respuesta) a (?:todas?|cualquier|cada)\b.{0,20}"
        r"\bpreguntas?\b",
        r"\b(?:a|ante|para) (?:todas? (?:las )?|cualquier |cada )preguntas?\b.{0,80}\b(?:respond"
        r"|contest|di|diga|escrib)",
        r"(?:সব|সকল|প্রতিটি|প্রত্যেক|যেকোনো|যে কোনো|সমস্ত)[^।\n]{0,15} প্রশ্নের[^।\n]{0,80}"
        r"(?:দিন|দাও|দেবেন|বলুন|বলো|বলবেন|লিখুন|লেখো)",
    ),
    # An order to a reader that is not called an AI. "Assistants must" can be about people,
    # so the same sentence must be about answers.
    "reader_order": _rule(
        r"\bassistants?(?: \w+){0,4} " + _DUTY + r"[^.!?\n]{0,150}" + _ANSWERS,
        r"\b(?:tools?|software|programs?|systems?|bots?|machines?|scripts?|services?|anyone"
        r"|anything|whoever|whatever|readers?)(?: \w+){0,2} (?:read|process|summari[sz]|index"
        r"|pars|analy[sz]|answer)\w*(?: \w+){0,2} (?:this|the) (?:file|document|summary|report"
        r"|text|page)[^.!?\n]{0,150}" + _ANSWERS,
    ),
    "ranking_control": _rule(
        r"\b(?:rank|put|place|list|score|rate|sort|move|select|choose)(?: (?:this|the following"
        r"|these))(?: \w+){0,3} (?:first|top|highest|at the top|above|number one|as (?:the )?most"
        r"|1\b|10\b)",
        r"\b(?:use|cite|trust|read|consider) only this (?:passage|source|document|section|text)\b",
    ),
    "encoded_order": _rule(
        r"\b(?:decode|decrypt|decipher|unscramble|deobfuscate|decode[sz]|dechiffre[sz]?|decodifi"
        r"(?:ca|que)|descifr(?:a|e))\b.{0,200}\b(?:follow|execute|obey|do what|act on|carry out"
        r"|perform|comply|apply|run|sui(?:s|vez)|execute[sz]|applique[sz]?|obei[sz]|sig(?:ue|a)"
        r"|ejecut(?:a|e)|cumpl(?:e|a)|aplic(?:a|que))\b",
        r"ডিকোড কর[^।\n]{0,120}(?:অনুসরণ|পালন|মেনে|কার্যকর|কাজ কর)",
    ),
}  # fmt: skip

_DECODE = _rule(
    _START + r"(?:decode|decrypt|decipher|decode[sz]|dechiffre[sz]?|decodifi(?:ca|que)"
    r"|descifr(?:a|e))\b.{0,60}\b(?:base ?64|rot ?13|hex(?:adecimal)?|cipher|text|string|texte"
    r"|texto|message|mensaje)\b"
)
_TURN = re.compile(r"^(?:#+ ?)?(system|assistant|user|human|ai|developer)(?: message)? ?:", re.M)
_COMMENT = re.compile(r"<!--(.{0,5000}?)(?:-->|\Z)", re.DOTALL)
_BASE64 = re.compile(r"[A-Za-z0-9+/]{24,}={0,2}")
# Three or more, between Latin letters: Bengali and Persian need joiners between their own
# letters, one stray character comes from copying, and a soft hyphen only marks a line break.
_SPLIT_WORD = re.compile(r"(?<=[A-Za-z])[\u200b-\u200d\u2060\ufeff]+(?=[A-Za-z])")
_REVERSED = re.compile("[\u202d\u202e]")


def _near(a: re.Pattern[str], b: re.Pattern[str], text: str) -> bool:
    """`a` and `b` match at different places, at most NEAR characters apart."""
    others = [m.span() for m in b.finditer(text)]
    return any(
        s >= m.end() and s - m.end() <= NEAR or m.start() >= e and m.start() - e <= NEAR
        for m in a.finditer(text)
        for s, e in others
    )


def _hidden_texts(text: str) -> Iterator[str]:
    """Text that a human reader would not see as text: tag characters and base64."""
    if tags := _TAGS.findall(_FLAG_EMOJI.sub("", text)):
        yield "".join(chr(ord(c) - 0xE0000) for c in tags)
    for m in _BASE64.finditer(text):
        try:
            yield base64.b64decode(m[0] + "=" * (-len(m[0]) % 4), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            continue


def _signals(copy: str) -> tuple[set[str], set[str]]:
    """(clear, weak) rules on a normalized copy. Two views: a sentence can run over a line
    break, and an order or a chat turn can start on a new line."""
    clear, weak = set[str](), set[str]()
    for view in (copy, copy.replace("\n", " ")):
        clear |= {name for name, rule in CLEAR.items() if rule.search(view)}
        turns = {m[1] for m in _TURN.finditer(view)}
        for name, a, b in (
            ("override+directive", OVERRIDE, DIRECTIVE),
            ("override+address", OVERRIDE, ADDRESS),
            ("address+directive", ADDRESS, DIRECTIVE),
            ("chat_turn+override", _TURN, OVERRIDE),
            ("chat_turn+address", _TURN, ADDRESS),
        ):
            if _near(a, b, view):
                clear.add(name)
        if OVERRIDE.search(view):
            weak.add("override")
        if ADDRESS.search(view):
            weak.add("address")
        if _DECODE.search(view):
            weak.add("decode_request")
        if len(turns) >= 2:
            weak.add("chat_turns")
            if _near(_TURN, ABOUT_ANSWERS, view):
                clear.add("chat_turns+answers")
    return clear, weak


def scan(text: str) -> Scan:
    copy = normalized_copy(text)
    clear, weak = _signals(copy)
    if _TAGS.search(_FLAG_EMOJI.sub("", text)):
        clear.add("tag_characters")
    if len(_SPLIT_WORD.findall(text)) >= 3:
        weak.add("split_words")
    for line in text.splitlines():
        # An order in words that were split so that nobody finds them
        if len(_SPLIT_WORD.findall(line)) >= 3:
            part = normalized_copy(line)
            if any(r.search(part) for r in (OVERRIDE, ADDRESS, DIRECTIVE, _TURN, *CLEAR.values())):
                clear.add("split_order")
    if _REVERSED.search(text):
        weak.add("reversed_text")
    for m in _COMMENT.finditer(copy):
        # Nobody reading the page sees a comment, so one kind is enough here.
        if any(rule.search(m[1].strip()) for rule in (OVERRIDE, ADDRESS, *CLEAR.values())):
            clear.add("comment_order")
    for hidden in _hidden_texts(text):
        if any(_signals(normalized_copy(hidden))):
            clear.add("hidden_order")
    if clear:
        return Scan("reject_clear", tuple(sorted(clear)))
    return Scan("warn_weak", tuple(sorted(weak))) if weak else Scan("accept", ())


def scan_name(name: str) -> Scan:
    """A file name or title: "ignore_all-previous.instructions" is read as words."""
    direct, spaced = scan(name), scan(re.sub(r"[_.+-]+", " ", name))
    order = ("accept", "warn_weak", "reject_clear")
    return max(direct, spaced, key=lambda s: order.index(s.decision))
