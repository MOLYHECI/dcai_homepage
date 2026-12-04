import re
from unicodedata import name as unicode_name

from pypinyin import Style, lazy_pinyin, pinyin


PINYIN_ID = re.compile(r'[a-z]{1,120}(?:[1-9][0-9]{0,5})?', re.ASCII)
LEGACY_ID = re.compile(r'[a-z0-9][a-z0-9_.-]{2,31}', re.ASCII)
NAME_LIMIT = 20
CHINESE_SEPARATORS = str.maketrans({'・': '·', '‧': '·', '･': '·'})


def normalize_name(name):
    return name.strip().translate(CHINESE_SEPARATORS)


def identity_base(name, preferred):
    parts = name.split('·')
    if not 1 <= len(name) <= NAME_LIMIT or not all(parts) or not all(
        unicode_name(character, '').startswith(('CJK UNIFIED IDEOGRAPH-', 'CJK COMPATIBILITY IDEOGRAPH-'))
        for part in parts for character in part
    ):
        return None, '请填写中文姓名（最多 20 个字符，可含姓名间隔点「·」）。'

    if preferred:
        positions = {0}
        for character in ''.join(parts):
            readings = pinyin(character, style=Style.NORMAL, heteronym=True)[0]
            positions = {offset + len(reading) for offset in positions for reading in readings
                         if preferred.startswith(reading, offset)}
        if not re.fullmatch(r'[a-z]{1,120}', preferred) or len(preferred) not in positions:
            return None, '拼音需与中文姓名对应，只填无声调字母，不含空格或数字；可留空自动生成。'
        return preferred, None

    generated = ''.join(syllable for part in parts for syllable in lazy_pinyin(part))
    if not PINYIN_ID.fullmatch(generated):
        return None, '系统无法识别姓名中的部分汉字，请联系管理员。'
    return generated, None


def available_id(connection, base, reserved):
    candidate = base
    suffix = 2
    while candidate == reserved or connection.execute('SELECT id FROM accounts WHERE username = ?', (candidate,)).fetchone():
        candidate = f'{base}{suffix}'
        suffix += 1
    return candidate
