from datetime import date
import re

from django.core.exceptions import ValidationError
from django.utils.crypto import salted_hmac


def normalize_identity_number(value):
    if not isinstance(value, str):
        raise ValidationError('身份证号须以文本格式填写，避免长数字精度丢失。')
    number = value.strip().upper()
    if not number:
        return ''
    if not re.fullmatch(r'[1-9][0-9]{16}[0-9X]', number):
        raise ValidationError('请填写完整的18位身份证号，末位可为X。')
    try:
        date(int(number[6:10]), int(number[10:12]), int(number[12:14]))
    except ValueError:
        raise ValidationError('身份证号中的出生日期无效。') from None
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    check = sum(int(digit) * weight for digit, weight in zip(number[:17], weights)) % 11
    if number[-1] != '10X98765432'[check]:
        raise ValidationError('身份证号校验位不正确，请核对后重新填写。')
    return number


def identity_parts(value):
    number = normalize_identity_number(value)
    if not number:
        return '', ''
    fingerprint = salted_hmac('workforce.employee.identity', number, algorithm='sha256').hexdigest()
    return fingerprint, number[-4:]
