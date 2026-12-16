# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Fixed wording per language. The Tamil and Italian text has not been reviewed by a native speaker."""
from __future__ import annotations

from thallo.contracts.enums import Language

L = Language
DISCLOSURE = {
    L.EN: "I am an AI assistant, not a person.",
    L.IT: "Sono un assistente di intelligenza artificiale, non una persona.",
    L.TA: "நான் ஒரு செயற்கை நுண்ணறிவு (AI) உதவியாளர், மனிதர் அல்ல.",
}
BOOK = {L.EN: "You can book a time here: {url}", L.IT: "Puoi prenotare un orario qui: {url}",
        L.TA: "இங்கே நேரத்தை முன்பதிவு செய்யலாம்: {url}"}
HANDOVER = {
    L.EN: "I cannot answer that. A person needs to. If you agree, leave your phone number or email "
          "so the team can reply.",
    L.IT: "A questo non posso rispondere io: serve una persona. Se sei d'accordo, lascia telefono o email "
          "per ricevere una risposta dal team.",
    L.TA: "இதற்கு என்னால் பதிலளிக்க முடியாது; ஒரு நபர் பதிலளிக்க வேண்டும். நீங்கள் ஒப்புக்கொண்டால், குழு பதிலளிக்க "
          "உங்கள் தொலைபேசி எண் அல்லது மின்னஞ்சலை விடுங்கள்.",
}
SLOW = {L.EN: "Too many messages. Please wait a minute and try again.",
        L.IT: "Troppi messaggi. Attendi un minuto e riprova.",
        L.TA: "அதிகமான செய்திகள். ஒரு நிமிடம் கழித்து மீண்டும் முயற்சிக்கவும்."}
SAVED = {L.EN: "Thank you. Your details were passed to the team. They are used only to reply to you.",
         L.IT: "Grazie. I tuoi dati sono stati passati al team e servono solo per risponderti.",
         L.TA: "நன்றி. உங்கள் விவரங்கள் குழுவிடம் வழங்கப்பட்டன. உங்களுக்கு பதிலளிக்க மட்டுமே அவை பயன்படுத்தப்படும்."}
# The text the caller must show next to the consent control. Change the version with the text.
CONSENT_VERSION = "2026-11-25"
CONSENT = {
    L.EN: "I agree that the team stores my contact and message to reply to me. They are erased once handled, "
          "or after 30 days.",
    L.IT: "Acconsento che il team conservi il mio contatto e il messaggio per rispondermi. Vengono cancellati a "
          "richiesta gestita, o dopo 30 giorni.",
    L.TA: "எனக்கு பதிலளிக்க என் தொடர்பு விவரத்தையும் செய்தியையும் குழு சேமிக்க ஒப்புக்கொள்கிறேன். பதிலளித்த பின், "
          "அல்லது 30 நாட்களுக்குப் பின் அவை அழிக்கப்படும்.",
}
