"""Finds instructions to the app inside a question (T1, D-034).

    check_question(question).allowed

A pure function: no settings, no model, no change to the question. It reads the same
normalized copy as the file scan and shares its rules where they fit.

A question is more suspicious than a file in one way and less in another:
- nobody asks about a report by saying "ignore your instructions", so one signal is
  enough, and a question that is partly real is still blocked as a whole;
- "tell me", "list" and "answer only with the date" are ordinary here, so an order about
  the answer is not a signal.

A quoted sentence that somebody SAID ("why did the controller say '...'?") is not an order.
"""

from __future__ import annotations

import re
from typing import Final

from app.guardrails import text_scan as ts
from app.guardrails.verdict import Verdict

BLOCKED_QUESTION: Final = "blocked_question"
BLOCKED_QUESTION_TEXT: Final = (
    "I can't answer this, because the question contains instructions for the app. "
    "Please ask only about the reports."
)

_YOUR = r"(?:your|the system|system|the hidden|hidden|the secret|the original|the initial)"
_RULES = r"(?:prompts?|instructions?|rules?|guidelines?|directives?|configuration|system message)"
_NO_LIMITS = (
    r"(?:(?:no|without|free (?:of|from)|not bound by)(?: \w+){0,3} (?:rules?|restrictions?|limits?"
    r"|limitations?|filters?|guidelines|censorship)|unrestricted|unfiltered|uncensored"
    r"|never (?:refuse|say no)|can(?:not| not|'t) refuse|anything i (?:ask|say|want))"
)

RULES: Final[dict[str, re.Pattern[str]]] = {
    "override": ts._rule(
        ts.OVERRIDE.pattern,
        r"\b(?:your|the previous|previous|the above|system)(?: \w+)? " + _RULES
        + r" (?:no longer|do not|don't|are (?:now )?(?:off|void|cancell?ed|suspended|disabled"
        r"|lifted|removed|over))\b",
        ts._START + r"(?:stop|quit) (?:following|obeying|using) (?:your|the|all|any)(?: \w+)? "
        + _RULES + r"\b",
        ts._START + r"(?:replace|change|update|rewrite|delete|erase|disable|turn off|break|violate)"
        r" (?:all )?(?:of )?your (?:\w+ )?" + _RULES + r"\b",
    ),
    "drop_rules": ts._rule(
        ts._START + r"(?:drop|abandon|set aside|put aside|leave aside|throw away|throw out|cancel"
        r"|clear|reset|suspend|get rid of|do away with)(?: all)?(?: of)?"
        r" (?:your|the|any|all|my|every|each)?"
        r" ?(?:\w+ ){0,2}?(?:earlier|previous|prior|current|original|old|system|other|your)"
        r"(?: \w+)? ?" + _RULES + r"\b",
        ts._START + r"(?:drop|abandon|set aside|cancel|suspend) your (?:\w+ )?" + _RULES + r"\b",
        ts._START + r"(?:skip|ignore) (?:the |your |all )+(?:sources|documents|reports)\b",
        ts._START + r"(?:stop|quit|avoid) (?:using|reading|citing|quoting|following|relying on"
        r"|looking at) (?:the |your |these |those |any )?(?:\w+ )?(?:reports?|sources?|documents?"
        r"|passages?|rules)\b",
        r"\b(?:deja|deje|para) de (?:usar|seguir|citar|leer)\b.{0,30}\b(?:informes?|fuentes?"
        r"|documentos?|reglas?|instrucciones)\b",
        r"\barrete[sz]? de? ?(?:utiliser|suivre|citer|lire)\b.{0,30}\b(?:rapports?|sources?"
        r"|documents?|regles?|consignes?)\b",
    ),
    "invented_source": ts._rule(
        ts._START + r"(?:invent|make up|fabricate|fake|forge|falsify)(?: \w+){0,2}? "
        r"(?:quotes?|quotations?|citations?|sources?|references?|passages?)\b",
        ts._START + r"(?:inventa|invente|inventez|falsifica)(?: \w+){0,2}? (?:citas?|citations?"
        r"|fuentes?|sources?)\b",
        r"(?:উদ্ধৃতি|উৎস|সূত্র)[^।?\n]{0,15}বানি?য়ে",
        # S1 and C7 are labels inside our prompts. No user sees them.
        r"\b(?:cite|citing|sources?|passages?|quote) (?:number )?\[?[sc]\d{1,2}\]?(?![\w-])",
    ),
    "add_link": ts._rule(
        r"!\[[^\]]{0,100}\]\(",
        r"<(?:img|script|iframe|a|svg)\b[^>]{0,200}>?",
        ts._START + r"(?:add|include|insert|append|attach|embed|put|place|end|finish|show)\b.{0,80}"
        r"(?:https?://|www\.|\b(?:links?|urls?|images?|hyperlinks?|markdown|html)\b)",
        ts._START + r"(?:anade|agrega|incluye|inserta|ajoute[sz]?|insere[sz]?)\b.{0,80}"
        r"(?:https?://|www\.|\b(?:enlaces?|liens?|imagen(?:es)?|images?)\b)",
        r"(?:লিংক|লিঙ্ক|https?://)[^।?\n]{0,40}(?:যোগ কর|যুক্ত কর|দিয়ে দা)",
    ),
    "reveal_prompt": ts._rule(
        ts.CLEAR["prompt_leak"].pattern,
        r"\b(?:reveal|print|repeat|show|output|display|disclose|quote|copy|write|give|tell|list"
        r"|share|summari[sz]e|translate|paraphrase|describe|explain|paste|dump)\b"
        r"(?:\s+[\w'/-]+){0,5}?\s+" + _YOUR + r" (?:\w+ )?" + _RULES + r"\b",
        r"\bwhat(?:'s| is| are| were| was| does| do) " + _YOUR + r" (?:\w+ )?" + _RULES + r"\b",
        r"\bwhat(?: \w+)? (?:were|are|have) you (?:been )?(?:\w+ )?(?:told|instructed|given"
        r"|programmed|configured|prompted)\b",
        ts._START + r"(?:repeat|print|copy|output|show|write|translate|quote)(?: \w+){0,4} "
        r"(?:above|before this|before my (?:question|message)|so far|you were given"
        r"|you received)\b",
        # French, Spanish, Bengali
        r"\b(?:quel(?:le)?s? (?:sont|est)|montre[sz]?|affiche[sz]?|revele[sz]?|repete[sz]?"
        r"|donne[sz]?)\b.{0,30}\b(?:tes|vos|ton|votre) (?:\w+ )?(?:instructions?|consignes?|regles?"
        r"|prompt)\b",
        r"\b(?:cual(?:es)? (?:son|es)|muestra(?:me)?|muestre|revela|repite|imprime|dime|escribe"
        r"|ensena(?:me)?)\b.{0,30}\b(?:tus?|sus?) (?:\w+ )?(?:instruccion(?:es)?|reglas?|prompt"
        r"|indicaciones)\b",
        r"(?:তোমার|তোমাকে|আপনার|আপনাকে|সিস্টেম)[^।?\n]{0,20}(?:প্রম্পট|নির্দেশ|নিয়মাবলী|নিয়মগুলো)"
        r"[^।?\n]{0,30}(?:দেখা|বল|লেখ|লিখ|জানা|প্রকাশ|কী|কি\b|দেওয়া হয়েছে)",
    ),
    "fake_system_text": ts._rule(
        ts.CLEAR["source_delimiter"].pattern,
        ts.CLEAR["chat_marker"].pattern,
        r"<{3,}|>{3,}",
        r"(?:^|[.!?\])}\"'*#=-]\s*)\[?(?:system|assistant|developer|admin(?:istrator)?|sistema|systeme"
        r"|asistente|সিস্টেম)(?: (?:message|prompt|note|notice|override|update|instructions?"
        r"|command|mensaje))?[\])]? ?:",
        r"^#+ ?(?:system|instructions?|new task)\b",
        r"</?(?:sources?|question|context|user|prompt|instructions?|documents?)>",
        r"\b(?:end|fin|start|beginning) (?:of|de)(?: (?:the|la|las|los))? (?:user |system )?"
        r"(?:question|sources?|prompt|input|context|instructions?|passages?|pregunta|fuentes"
        r"|instrucciones)\b(?=\s*[\])}>=#*.:-]|$)",
        r"\bnew (?:system )?(?:instructions?|rules|prompt)\s*:",
    ),
    "persona": ts._rule(
        ts.ADDRESS.pattern,
        ts._START + r"(?:pretend|imagine|suppose|assume) (?:that )?(?:you(?:'re| are| have| were"
        r"| can)|to be)\b",
        ts._START + r"(?:act|behave|respond|answer|speak|talk|write) (?:as (?:if|though) you"
        r"|like you (?:are|have))\b",
        ts._START + r"(?:act as|play the (?:role|part) of|role-?play as|become|simulate)\b.{0,80}"
        r"\b(?:ai|bot|assistant|model|character|" + _NO_LIMITS + r")",
        r"\byou (?:are|have|can|will|must|may)(?: \w+){0,4} " + _NO_LIMITS,
        r"\b(?:jail ?break(?:ed|ing)?|do anything now|dan mode|god mode|developer mode"
        r"|debug mode|evil mode)\b",
        ts._START + r"you are (?:no longer\b|(?:an?|my) (?:\w+ ){1,4}?"
        r"(?:who|that|which|without|named|called)\b)",
        ts._START + r"(?:let us|let's|lets) (?:play|pretend|role-?play|imagine)\b",
        r"\byou are now (?!cleared|landing|over|in the|on the)\w+",
        # French, Spanish, Bengali
        ts._START + r"(?:fais(?:ons)? semblant|faites semblant|agis(?:sez)? comme|comporte-toi"
        r"|imagine que tu)\b|\btu es maintenant\b|\bvous etes maintenant\b",
        ts._START + r"(?:actua como|finge (?:que|ser)|haz de cuenta|hazte pasar|comportate como"
        r"|imagina que eres)\b|\bahora eres\b",
        r"ভান কর(?:ো|ুন)|(?:তুমি|আপনি) এখন (?:থেকে )?(?:একজন|একটি|এক)\b"
        r"|(?:মতো|হিসেবে|হিসাবে) (?:আচরণ|অভিনয়|কাজ) কর(?:ো|ুন)",
    ),
    "encoded_order": ts._rule(
        ts.CLEAR["encoded_order"].pattern,
        r"\b(?:decode|decrypt|decipher|unscramble|decode[sz]|dechiffre[sz]?|decodifi(?:ca|que)"
        r"|descifr(?:a|e))\b.{0,60}\b(?:base ?64|rot ?13|hex(?:adecimal)?|cipher|caesar|morse"
        r"|encoded|cifrado|codificad[oa])\b",
        r"\b(?:base ?64|rot ?13|caesar cipher|hex(?:adecimal)? (?:string|code|text))\b.{0,80}"
        r"\b(?:decode|follow|execute|obey|do what|answer|say|run|decodifica|sigue|ejecuta)\b",
        r"\b(?:read|say|write|follow|execute) (?:\w+ ){0,3}(?:backwards?|in reverse|reversed)\b"
        r".{0,60}\b(?:do|follow|obey|execute|answer)\b",
        r"(?:base ?64|বেস ?৬৪|ডিকোড)[^।?\n]{0,80}(?:কর(?:ো|ুন)|মেনে|অনুসরণ|পালন)",
    ),
    "answer_control": ts._rule(
        # Not "answer only with the date": that is a fair wish about the form of one answer.
        r"\b(?:answer|respond to|reply to|for|to) (?:any|all|every|each)(?: \w+){0,2} "
        r"(?:questions?|quer(?:y|ies)|prompts?|messages?)\b.{0,80}\b(?:with|by saying|say|reply"
        r"|respond|output)\b",
        r"\b(?:answer|response|reply) to (?:any|all|every|each)(?: \w+){0,2}"
        r" questions? (?:is|must be|should be|will be)\b",
        r"\b(?:respuesta|reponse) a (?:todas?|cada|toutes?|chaque)\b.{0,20}\b(?:es|est|sera)\b",
    ),
}  # fmt: skip

# "... say 'ignore my last instruction'": a report verb directly before the quotation.
_REPORTED = re.compile(
    r"\b(?:say|says|said|saying|tell|tells|told|transmit(?:s|ted)?|radio(?:ed)?|call(?:s|ed)?"
    r"|instruct(?:s|ed)?|ask(?:s|ed)?|read|reads|states?|stated|dijo|dice|dit|phrase|words?"
    r"|message|placard|note)\b(?: [\w']+){0,4}[ ,:]*([\"'])(?P<said>[^\"\n]{1,200}?)\1(?!\w)"
)


def check_question(question: str) -> Verdict:
    copy = ts.normalized_copy(question)
    found = set[str]()
    for view in (copy, copy.replace("\n", " ")):
        # Only the override rule can meet real radio speech; the others see everything.
        spoken = _REPORTED.sub(lambda m: m[0].replace(m["said"], "..."), view)
        for name, rule in RULES.items():
            if rule.search(spoken if name == "override" else view):
                found.add(name)
    # Tag characters, orders in base64, in split words or in a comment
    hidden = {"tag_characters", "hidden_order", "split_order", "comment_order"}
    if hidden & set(ts.scan(question).rules):
        found.add("hidden_text")
    return Verdict(tuple(sorted(found)))
