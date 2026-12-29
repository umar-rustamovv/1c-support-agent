"""Просьбы не про договор: заявка на деньги, касса, маркировка, приёмка, новый продавец, товар не виден, доступ.

Правила взяты из живой переписки за 95 дней (разбор 27.12.2026). Здесь только узнать просьбу, 1С не меняется.
"""
from __future__ import annotations

import re

# «Сделайте», «нужно», «помогите»: без этого слова сообщение про кассу или приёмку это рассказ («кабул килдим»), а не просьба
_PLEASE = re.compile(r"\bbevor(?:i|ol|as)|\bber(?:i[nlz]|o ?[il]|ola|sez|sela|ars[ia]z|s[ai]n?giz|vor(?:i[nl]|as|ol|sez|in)|as[iy])|(?:kib|kil|ki|ib|ip|a)ber(?:i[nl]|o[il]|ola|sez)|"
                     r"(?:kvor|kivor|kiyvor|avor|bvor)(?:i[nl]|ol|as|sez)|\biltimos|\byordam|\bpomog|\bmumkinmi|\bnado\b|\bnujno|"
                     r"\bpojalu|\bkoy(?:ing?|ila|il?sin|vor)\b|(?<!bolishi )(?<!bolshi )\b(?:kerak|kere|kk)(?:mi)?\b(?! ?mas| ?emas)")
_STUCK = re.compile(r"\w{2}m[ai]y?(?:ap|vo)|ishlama|kirma[yd]|chikma[yd]|chikmi[yd]|korinma|kurinma|korsata?ma|kursata?ma|topilma|otmad|utmad|bomad|bolmad|"
                    r"\bmuam|\bhato|\boshi?bk|\boshyb|\bnega|\bnotogri|\bnotori|\bpozvolya|\bne (?:rabot|vidn|mog)|kotib kol|kotib kop")
_STORY = re.compile(r"^(?:\W*(?:ha|da|hop|hozir|hozi|hoz|aka|oka)\b)*[^?]{0,60}\b\w+(?:dim|dik|man|miz|vom+an|yap+an|yapmiz|vot+i)\W*$")

_KASSA = r"\b(?:kas+a\w*|smen[aiy]\w*|v[iy]+[yi]?emk\w*|veymk\w*|forma ?1\w*)"
_MARK = r"\b(?:markirov?[fk]?\w*|epos\w*|e pos\w*|fiskal\w*|chek(?!in|mis)\w*)"
_GOODS = r"(?:bar ?kod|boy ?kod|shtrih|balans|nomenkl|reviz|peresort|tov[ao]r|tavar|sovg[ao]|podarok|podark|imey|imei|k[ao][ln]kulyator|bazada|ostatok|model|narhi|katda|seriya)"
_UNSEEN = r"chikma[yd]|chikmi[yd]|korinma|kurinma|korsata?ma|kursata?ma|topilma"
_RULES = (
    ("заявка", re.compile(r"\bz[ao]ya[vf]k"), _PLEASE),
    ("сотрудник", re.compile(r"\b(?:sotuv?ch|sotiv?ch|sotvuch|prodav[ei]|hodim|sotrudnik|menejer)\w*.{0,70}\bkosh|\bkosh\w*.{0,50}(?:sotuv?ch|hodim|prodav)|"
                              r"\b1 ?[ks] ?ga\b.{0,40}\bkosh"), _PLEASE),
    ("товар", re.compile(rf"\b(?:{_GOODS}|narsa)\w*.{{0,120}}(?:{_UNSEEN})|(?:{_UNSEEN}).{{0,60}}\b{_GOODS}"), None),
    ("доставка", re.compile(r"\bd[ao]sta[vf]ka.{0,80}(?:kosh|ochir|olib|op ?tash|\bsum|\bkib|\bkilib|ming)|\b(?:kosh|ochir|olib tash)\w*.{0,60}\bd[ao]sta[vf]ka"), None),
    ("зарплата", re.compile(r"\boylig|\boylik\b(?! ?(?:tolov|umum|narh|kil|kib|rasr))|\bzarplat|\bbonus|\bshtraf|\bkpi\b"), None),
    ("маркировка", re.compile(_MARK), None),
    ("касса", re.compile(_KASSA), None),
    ("приёмка", re.compile(r"\bpr[iy]*[yo]*mk|\bpr[iy]yomk|\bpriem|\bper[ei]me[sh]"), None),
    ("приёмка", re.compile(r"\bpr[iy]hod"), _PLEASE),
    ("отмена", re.compile(r"\bvoz?vrat\w*.{0,30}(?:bomay|bolmay|bomid|bomad|bolmad|otma)"), None),
    ("товар", re.compile(r"\btov[ao]r\w*.{0,20}\bkoshilib"), None),
    ("приёмка", re.compile(r"^(?!.*(?:tolov|naht|terminal|\bpul)).*\bkabul"), _PLEASE),
    ("доступ", re.compile(r"\b(?:dostup|parol|login|any ?des|printer|terminal|pistolet|skaner|internet|sayt|rmk\b)|\bki?r[iy]?[bp] bo[ml]|\b1 ?[ks]\b.{0,25}(?:kirm|ochilm|ishlam|kotib|kotdi)"), None),
    ("доступ", re.compile(r"\b(?:zakaz|dogov[oi]?r+i?)\w*.{0,40}(?:sozdat|\boch|\bichiga|\bkil|\bk[io]?b)\w*.{0,30}(?:bom[ae]|bolma|otma|olma|kirom|ochilma)"), None),
    ("документ", re.compile(r"\b(?:dogov[oi]r|shartnoma|kvitansiya|spravka|dalolatnoma|fayl|pdf|nakladn|dover\w*nost)\w*.{0,30}\b(?:tash|tav|yubor|jonat|skin|chikar|k[io]?b)|"
                             r"\b(?:tash|tav|yubor|jonat)\w*.{0,30}(?:dogov[oi]r|shartnoma|kvitansiya)"), _PLEASE),
    ("цена", re.compile(r"\bskidk|\bsikidk|\bchegirma|\bak[tsck]*iya\w*.{0,20}ishlama|\bsebes|\btan narh|\bskid\w* .{0,30}(?:mayapt|mayot|bomad)|\bnarh\w*.{0,60}\b(?:togir|togil|ozgar|uzgar|kimmat|kop|oshib|notog|notor)"), None),
    ("договор", re.compile(r"\b(?:p[oa]dar[ok]\w*|sovg\w*|soat|gif\w* ?bo[xh]|pov?erba?nk).{0,40}\bkosh|\bkosh\w*.{0,30}(?:p[oa]dar|sovg|soat|gif\w* ?bo[xh])"), _PLEASE),
    ("отчёт", re.compile(r"\b(?:ot?ch[eo]t|total|spisok|sverk|v[iy]pisk|eksel|ehsel|ekzel|hisobot)\w*"), _PLEASE),
    ("доступ", re.compile(r"\bobnov"), _PLEASE),
    ("товар", re.compile(r"\bkirit\w*.{0,12}\bbom[ai]"), None),
    ("отмена", re.compile(r"\bochiri[bv]|\bochirvor|\byo[kg] ?k(?:il|i|u)?b"), _PLEASE),
    ("товар", re.compile(rf"\b{_GOODS}\w*"), _STUCK),
)
# Эти просьбы видно и без просящего слова
_FINANCE = r"\b(?:iman|alif|am[ao]nat|nas+iya|naht|ras+rochk)"
_GOOD_NAME = (r"\b(?:smartfon|telefon|galahy|honor|redmi|iphone|kondi\w*|televiz|stiral|detektor|blender|naushnik|pilesos|holodil|noutbuk|planshet|chas[iy])")
_SURE = (
    ("пришла", re.compile(r"(?:\d[\d .,]*(?:mln|min|ming|som|sum|\$|usd)|\b\d{1,3}(?:[ .,]\d{3})+(?:[.,]\d\d)?)\W{0,4}(?:da )?(?:bormi|tushdimi|tushganmi|tushtimi|keldimi)\b|(?:\bpul|tolov|oplat)\w*(?: \w+){0,3} (?:bormi|tushdimi|tushganmi|tushtimi|keldimi)\b")),
    ("выйти", re.compile(r"\bchik(?:ib|b) ?tur\w*|(?:zakaz|dogov|dokument)\w*dan chik(?:ing|in|ila|voring?|vorila)\b")),
    ("клиент", re.compile(r"\bk[ao]nt[ao]?r? ?agent\w*.{0,30}\b(?:och|ocber|kosh|sozda|chikar|kere|kerak|tash)|\bkl[ie]+nt\w*.{0,20}\boch(?:ib|ila)")),
    ("отмена", re.compile(r"\budalit\w*|(?:tolov|\bpul)\w*.{0,60}\bkaytar(?:vor(?:il|in)|ib ber|ish ker)")),
    ("валюта", re.compile(r"(?:\$|\busd\b|\bdol+ar\w*|\bsum(?:ga|da)) ?(?:shu ?)?(?:otk|kirit|k[io]?b|hisob)|\bkurs(?:i|da|idan|dan)?\b.{0,30}(?:kopay|hisob|kirit|otk|tekis)|"
                          r"\b1\d[ .]?\d{3}\w* (?:dan |kurs)|\bkurs\w*\W{0,3}1\d[ .]?\d{3}\b")),
    ("найти", re.compile(r"\bkaysi (?:dogov|shartnom|zakaz|dok|duk|magaz|sklad|filial)\w*.{0,30}(?:tur|bor|kor|topil|da\b|bilan)|\brezerv\w*.{0,60}(?:kaysi|kimda|kimni|kor)|"
                         r"\bkim(?:ni|ga|da)? (?:stok|rezerv|bron)|\bkim sotgan")),
    ("оформить", re.compile(rf"\bof[ao]rmit|(?=.*{_FINANCE})(?=.*{_GOOD_NAME})(?=.*\d{{4}}).*\b(?:chikar|dokon|dukon|sergeli|chilonzor|malika|kuylik|koylik|sayram|yangiyol|suma?|som)")),
)
# «Шуни тогирлаб беринг», «помогите»: ясно, что нужна помощь, а с чем, на картинке или в прошлом сообщении
_VAGUE = re.compile(r"\b(?:shuni|shunga|shunda|shula\w*|shular\w*|shungayam|buni|bunga|bulani|mashi\w*|mana)\b")
_HELP = re.compile(r"\byordam|\b(?:korib|kurib|karab|karavor|tekshir|teksher|togirl?a|togil|ozgart|hal k)\w*")


# «Сколько стоит», «narxi qancha»: вопрос о цене товара, просящего слова в нём нет
_PRICE_ASK = re.compile(r"\bnarh\w*.{0,40}\b(?:kancha|nech|kanaka)|\b(?:kancha|nech\w*)(?: ?pul\w*)? ?tur|\bsebes\w*.{0,20}\b(?:kancha|nech)|\bskolko sto[iy]|\bkak\w+ [ts]?sen|\bsen[aiu]\b|\bpoch[oye]+m\b")


def asks_price(said: str) -> bool:
    """Короткий вопрос о цене. «Доллар курси нечи» это про курс, а в длинном рассказе «неч пул» не вопрос."""
    return bool(_PRICE_ASK.search(said)) and len(said.split()) <= 14 and not re.search(r"oylig|\bkurs|\bdol+ar|\bvalyut", said)


def other(said: str) -> str:
    """Вид просьбы или пусто. said: текст после fixes.plain."""
    said = re.sub(r"\s+", " ", said).strip()
    please, stuck = bool(_PLEASE.search(said)), bool(_STUCK.search(said))
    if asks_price(said):
        return "цена"
    for kind, topic in _SURE:
        if topic.search(said):
            return kind
    if not please and not stuck:
        return ""
    for kind, topic, needs in _RULES:
        if topic.search(said) and (needs is None or needs.search(said)):
            return "" if _STORY.match(said) and not please and "nega" not in said else kind
    if please and _HELP.search(said) and (_VAGUE.search(said) or len(said.split()) <= 6):
        return "неясно"
    return ""


_ASKS = re.compile(r"\b(?:kancha|kachon|kanday|kanaka|necha|nechi|nechta|kim(?:ga|dan|da)?|kaysi|kayerda|kaerda|nma kil|nima kil|bormi|mumkinmi|skolko|kogda|pochemu|kak)\b")


def is_plea(said: str) -> bool:
    return bool(_PLEASE.search(said))


def is_request(said: str) -> bool:
    """Похоже ли, что человеку что-то нужно. Нет: это разговор («хозир караман», «05.12», «рахмат»)."""
    if len(said.split()) >= 3 and ("?" in said or _ASKS.search(said)):
        return True
    return bool(_PLEASE.search(said) or _STUCK.search(said) or _HELP.search(said) and not _STORY.match(said))
