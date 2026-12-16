# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Deterministic reading of a visitor's text. No model. The text is untrusted data: it is compared
with approved phrasings and never interpreted, stored or echoed.

A question matches a phrasing only when, after dropping a few filler words, it is the SAME sequence of
words. One unknown or extra word ("not", "ignore", a name) is no match, so it goes to a person.
"""
from __future__ import annotations

import re
import unicodedata

from thallo.contracts.enums import Language
from thallo.engage.records import Category
from thallo.engage.triage import fold, triage

_FILLER = {
    Language.EN: "hello hi please the a an do does you your is are",
    Language.IT: "ciao salve buongiorno buonasera per favore il lo la i gli le un uno una",
    Language.TA: "வணக்கம் தயவுசெய்து நீங்கள் உங்கள்",
}
BOOKING = {
    Language.EN: ("book", "booking", "booking link", "i want to book", "i would like to book", "can i book",
                  "how can i book", "how do i book", "book a visit", "book an appointment", "make an appointment",
                  "i want to book an appointment", "can i book an appointment", "book a call"),
    Language.IT: ("prenota", "prenotare", "prenotazione", "vorrei prenotare", "voglio prenotare", "posso prenotare",
                  "come prenoto", "come posso prenotare", "appuntamento", "vorrei un appuntamento",
                  "prenotare un appuntamento", "vorrei prenotare un appuntamento"),
    Language.TA: ("முன்பதிவு", "முன்பதிவு செய்ய", "முன்பதிவு செய்ய வேண்டும்", "சந்திப்பு முன்பதிவு"),
}
_PERSON = (r"\b(human|person|someone|somebody|agent|operator|manager|staff|owner|representative|call me|contact me)\b",
           r"\b(umano|umana|persona|qualcuno|operatore|operatrice|responsabile|titolare|chiamatemi|contattatemi)\b",
           "மனிதர", "நபர", "ஊழியர", "மேலாளர", "உரிமையாளர")
_PRICE = (r"\b(price\w*|pricing|cost\w*|how much|quot(e|es|ation)|fees?|charges?|cheap\w*|expensive|discount\w*|offers?"
          r"|deals?|rates?|tariffs?|emi|financ\w*|loans?|instal\w*|money|pay\w*|euros?|rupees?|dollars?|rs|inr|eur)\b",
          r"\b(prezz\w*|cost[aoi]\w*|quanto|tariff\w*|preventiv\w*|scont\w*|offert\w*|promozion\w*|rat[ae]|rateizz\w*"
          r"|finanziament\w*|pagar\w*|pagament\w*|soldi)\b",
          "விலை", "எவ்வளவு", "கட்டண", "தள்ளுபடி", "சலுகை", "தவணை", "கடன்", "ரூபாய", "செலவு", r"[€$£₹]")
_HEALTH = (r"\b(health\w*|medic\w*|doctors?|hospital\w*|pain\w*|allerg\w*|pregnan\w*|diseas\w*|symptom\w*|cure\w*"
           r"|treat\w*|therap\w*|diagnos\w*|drugs?|pills?|sick|ill(ness)?|diabet\w*|cancer|side effects?|emergency)\b",
           r"\b(salute|sanitari\w*|medic\w*|dottor\w*|ospedal\w*|dolor\w*|allergi\w*|incint\w*|gravidanz\w*|malatti\w*"
           r"|malat[oa]|sintom\w*|cura\w*|terapi\w*|diagnos\w*|farmac\w*|diabet\w*|tumor\w*|emergenz\w*)\b",
           "மருத்துவ", "மருந்து", "உடல்நல", "நோய", "வலி", "ஒவ்வாமை", "கர்ப்ப", "சிகிச்சை", "அவசர")
_LEGAL = (r"\b(legal\w*|law|laws|lawyer\w*|sue|court\w*|contract\w*|liab\w*|gdpr|privacy|warrant\w*|guarantee\w*|rights"
          r"|complian\w*|tax\w*|insurance|insured|certif\w*|licen[cs]\w*|regulation\w*|police)\b",
          r"\b(legal\w*|legge|leggi|avvocat\w*|tribunal\w*|contratt\w*|responsabilit\w*|gdpr|privacy|garanzi\w*|garantit\w*"
          r"|diritt\w*|tass[ae]|iva|assicura\w*|certificat\w*|licenz\w*|normativ\w*|polizia)\b",
          "சட்ட", "வழக்கு", "வழக்கறிஞர", "நீதிமன்ற", "ஒப்பந்த", "உத்தரவாத", "வாரண்டி", "காப்பீடு", "வரி", "காவல்", "உரிமம்")
_COMPLAINT = (r"\b(complain\w*|refund\w*|problem\w*|angry|unhappy|bad|late|damag\w*|fault\w*|defect\w*|cancel\w*"
              r"|returns?)\b",
              r"\b(reclam\w*|lament\w*|rimbors\w*|problem\w*|arrabbiat\w*|ritard\w*|danneggiat\w*|difett\w*|guast\w*"
              r"|annull\w*|reso)\b",
              "புகார", "பிரச்சனை", "பிரச்சினை", "திரும்பப்", "பழுது", "சேதம", "மோசம", "ஏமாற்று", "கோபம")


def _compile(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    # A Tamil stem goes through the same fold as the text. Its final vowel sign stays (it is a letter part).
    return tuple(re.compile(fold(p) if any("஀" <= c <= "௿" for c in p) else p) for p in patterns)


# Order matters: the first hit names the reason. Any hit hands over.
SENSITIVE = (("health", _compile(_HEALTH)), ("legal", _compile(_LEGAL)), ("complaint", _compile(_COMPLAINT)),
             ("price", _compile(_PRICE)), ("person_requested", _compile(_PERSON)))
_TRIAGE = {Category.CRISIS: "complaint", Category.ABUSE: "complaint", Category.COMPLAINT: "complaint"}


def sensitive(text: str) -> str | None:
    """Why this text always goes to a person, or None."""
    t = fold(unicodedata.normalize("NFKC", text))
    for reason, patterns in SENSITIVE:
        if any(p.search(t) for p in patterns):
            return reason
    return _TRIAGE.get(triage(text).category)


def words(text: str, language: Language) -> tuple[str, ...] | None:
    """Content words in order, or None when the text holds control, invisible or symbol characters."""
    t = unicodedata.normalize("NFKC", text).casefold()
    out = []
    for ch in t:
        kind = unicodedata.category(ch)
        if kind[0] in "PZ" or ch in "\n\t\r":
            out.append(" ")
        elif kind[0] in "LMN":
            out.append(ch)
        else:
            return None
    filler = _FILLER_SETS[language]
    return tuple(w for w in "".join(out).split() if w not in filler)


_FILLER_SETS = {k: frozenset(unicodedata.normalize("NFKC", v).casefold().split()) for k, v in _FILLER.items()}
_BOOKING_WORDS = {k: frozenset(words(p, k) for p in v) for k, v in BOOKING.items()}
_HINT_EN = frozenset("the is are do does you your what where when how can i want have".split())
_HINT_IT = frozenset("il lo gli che cosa dove quando come posso vorrei avete siete fate ciao buongiorno".split())


def booking_language(text: str, first: Language) -> Language | None:
    """The language in which this asks to book, trying `first` first; None when it does not."""
    return next((x for x in (first, *Language) if words(text, x) in _BOOKING_WORDS[x]), None)


def detect(text: str, fallback: Language) -> Language:
    """The visitor's language: Tamil by script, English or Italian by common words, else the caller's."""
    if any("஀" <= c <= "௿" for c in text):
        return Language.TA
    seen = set(re.findall(r"[a-z]+", text.casefold()))
    en, it = len(seen & _HINT_EN), len(seen & _HINT_IT)
    return Language.EN if en > it else Language.IT if it > en else fallback
