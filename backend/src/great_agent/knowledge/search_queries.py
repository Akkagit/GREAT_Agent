"""Local keyword expansion. Only the deliberately bounded current question is accepted."""
from dataclasses import dataclass
import re

# A compact bilingual index for GREAT's subject area. Keep unfamiliar identifiers intact.
_TERMS = (
    ('实时服务', 'real-time service', 'RTS'), ('精密单点定位', 'precise point positioning', 'PPP'),
    ('模糊度固定', 'ambiguity resolution', 'AR'), ('模糊度解算', 'ambiguity resolution', 'AR'),
    ('北斗', 'BeiDou', 'BDS'), ('全球导航卫星系统', 'global navigation satellite system', 'GNSS'),
    ('国际GNSS服务', 'International GNSS Service', 'IGS'), ('实时动态定位', 'real-time kinematic', 'RTK'),
    ('低轨卫星', 'low Earth orbit', 'LEO'), ('多路径', 'multipath', ''),
    ('电离层', 'ionosphere', ''), ('对流层', 'troposphere', ''),
    ('轨道', 'orbit', ''), ('钟差', 'clock', ''), ('改正数', 'corrections', ''),
    ('收敛', 'convergence', ''), ('精度', 'accuracy', ''), ('实时', 'real-time', ''),
    ('精密', 'precise', ''), ('产品', 'products', ''), ('偏差', 'bias', ''),
    ('超快速', 'ultra-rapid', ''), ('分析中心', 'analysis centers', ''),
    ('广播星历', 'broadcast ephemeris', ''), ('星历', 'ephemeris', ''),
    ('卫星信号', 'satellite signals', ''), ('接口控制文件', 'interface control document', 'ICD'),
    ('周跳', 'cycle slip', ''), ('相位', 'phase', ''), ('多频', 'multi-frequency', ''),
    ('观测值', 'observations', ''), ('融合', 'integration', ''), ('增强', 'augmentation', ''),
    ('机器学习', 'machine learning', 'ML'), ('深度学习', 'deep learning', ''),
    ('神经网络', 'neural network', ''), ('大语言模型', 'large language model', 'LLM'),
    ('综述', 'review', ''), ('标准', 'standard', ''), ('数据格式', 'data format', ''),
)
_AUTHORITIES = (
    (r'\bIGS\b|国际GNSS服务|RINEX', 'igs.org'), (r'\bBDS\b|北斗|BeiDou', 'beidou.gov.cn'),
    (r'\bIERS\b', 'iers.org'), (r'\bNASA\b|CDDIS', 'nasa.gov'), (r'\bESA\b', 'esa.int'),
)
_OFFICIAL = re.compile(r'官网|官方网站|官方|\bofficial\b', re.I | re.ASCII)


@dataclass(frozen=True)
class SearchQueries:
    zh: str
    en: str
    web: str
    domain: str
    official: bool


def keywords(question: str) -> SearchQueries:
    text = ' '.join(question[:70].split())
    # Technical identifiers such as PPP-B2b and PPP-AR must survive segmentation.
    words = [w.rstrip('.-') for w in re.findall(r'[A-Za-z0-9][A-Za-z0-9.+-]{0,35}', text)]
    ids = [w for w in words if w.lower() not in {
        'and', 'or', 'not', 'the', 'of', 'a', 'an', 'in', 'is', 'are', 'what', 'how',
        'please', 'for', 'to', 'on', 'which', 'about', 'from', 'with', 'official'}]
    en = list(ids)
    labels = {part.lower() for w in ids for part in w.split('-')}
    zh = []
    for cn, english, acronym in _TERMS:
        if cn in text:
            en.append(english)
            if acronym and len(acronym) >= 3:
                en.append(acronym)
        elif (english.lower() in text.lower() or
              (acronym and acronym.lower() in labels)):
            zh.append(cn)
    if ('igs' in labels or '国际GNSS服务' in text) and re.search(r'实时|\bRTS\b|real.time', text, re.I | re.ASCII):
        en = ['IGS', 'RTS', 'real-time service', *(w for w in en if w != 'real-time')]
    if not re.search('[a-zA-Z]', text) and not any(cn in text for cn, _, _ in _TERMS):
        # Keep the actual topic when the only extracted ASCII token is a year.
        en = []
    def unique(tokens):
        return ' '.join(dict.fromkeys(tokens))
    english = unique(en)[:150] or text
    chinese = unique([text, *zh]).strip()[:110]
    official = bool(_OFFICIAL.search(text))
    # ASCII boundaries also recognise adjacent Chinese characters in e.g. 请查IGS官网.
    domains = [d for regex, d in _AUTHORITIES if re.search(regex, text, re.I | re.ASCII)]
    domain = domains[0] if len(domains) == 1 else ''
    if official and domain:
        # An organisation acronym alone loses the rest of an unfamiliar Chinese question.
        web = english if domain != 'beidou.gov.cn' and len(english.split()) > 1 else text
    elif re.search('[一-鿿]', text) and any(cn in text for cn, _, _ in _TERMS):
        web = unique([text, english])
    else:
        web = text if re.search('[一-鿿]', text) else chinese
    return SearchQueries(chinese, english, web[:70].strip(), domain, official)


def is_domain(host, domain):
    return bool(domain) and (host == domain or host.endswith('.' + domain))


def authority(host, preferred=''):
    if is_domain(host, preferred):
        return 4
    if any(is_domain(host, d) for d in ('igs.org', 'iers.org', 'esa.int', 'nasa.gov', 'bkg.bund.de',
            'beidou.gov.cn', 'gps.gov', 'noaa.gov', 'isro.gov.in', 'gsc-europa.eu')):
        return 3
    if re.search(r'\.(?:edu|gov|edu\.cn|ac\.cn|gov\.cn|ac\.uk|ac\.jp)$', host):
        return 2
    if any(is_domain(host, d) for d in ('doi.org', 'ieee.org', 'springer.com', 'sciencedirect.com',
                                        'nature.com', 'wiley.com', 'arxiv.org', 'copernicus.org')):
        return 1
    if any(is_domain(host, d) for d in ('baidu.com', 'mayiwenku.com', '51cto.com', 'csdn.net')):
        return -1
    return 0
