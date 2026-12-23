"""Recognise the ways providers and operators name a language."""

from typing import Dict, Optional

# English name followed by its ISO 639-1 and 639-2/3 codes and other spellings.
_LANGUAGES = """
Afrikaans af afr
Albanian sq sqi alb
Arabic ar ara
Armenian hy hye arm
Azerbaijani az aze
Basque eu eus baq
Belarusian be bel
Bengali bn ben
Bosnian bs bos
Bulgarian bg bul
Catalan ca cat
Chinese zh zho chi cmn mandarin
Croatian hr hrv
Czech cs ces cze
Danish da dan
Dutch nl nld dut flemish
English en eng
Estonian et est
Finnish fi fin
French fr fra fre
Galician gl glg
Georgian ka kat geo
German de deu ger
Greek el ell gre
Hebrew he heb
Hindi hi hin
Hungarian hu hun
Icelandic is isl ice
Indonesian id ind
Irish ga gle
Italian it ita
Japanese ja jpn
Kazakh kk kaz
Korean ko kor
Latvian lv lav
Lithuanian lt lit
Macedonian mk mkd mac
Malay ms msa may
Maltese mt mlt
Norwegian no nor nb nob nn nno bokmål bokmal nynorsk
Persian fa fas per farsi
Polish pl pol
Portuguese pt por
Romanian ro ron rum
Russian ru rus
Serbian sr srp
Slovak sk slk slo
Slovenian sl slv
Spanish es spa castilian
Swahili sw swa
Swedish sv swe
Tagalog tl tgl fil filipino
Tamil ta tam
Thai th tha
Turkish tr tur
Ukrainian uk ukr
Urdu ur urd
Vietnamese vi vie
Welsh cy cym wel
"""

_NAMES: Dict[str, str] = {
    alias: name
    for name, *aliases in (line.split() for line in _LANGUAGES.strip().splitlines())
    for alias in (name.lower(), *aliases)
}
# Names of more than one word, which the table above cannot hold.
_NAMES.update(
    dict.fromkeys(
        ("norwegian bokmål", "norwegian bokmal", "norwegian nynorsk"), "Norwegian"
    )
)


def language_name(value: Optional[str]) -> Optional[str]:
    """Return the English name for a language code or name, if known."""
    return _NAMES.get(value.strip().lower()) if value else None
