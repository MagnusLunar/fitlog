"""体成分与围度指标。身高和围度用 cm，体重用 kg，体脂率用百分数。"""

from bisect import bisect_right
from math import log10


def navy_body_fat_pct(sex, height_cm, waist_cm, neck_cm, hip_cm=None):
    if not height_cm or height_cm <= 0 or not waist_cm or not neck_cm:
        return None
    if sex == "male" and waist_cm > neck_cm:
        density = 1.0324 - 0.19077 * log10(waist_cm - neck_cm) + 0.15456 * log10(height_cm)
    elif sex == "female" and hip_cm and waist_cm + hip_cm > neck_cm:
        density = 1.29579 - 0.35004 * log10(waist_cm + hip_cm - neck_cm) + 0.22100 * log10(height_cm)
    else:
        return None
    pct = 495 / density - 450 if density > 0 else 0
    return pct if 2 <= pct <= 60 else None


def fat_mass(weight_kg, body_fat_pct):
    return weight_kg * body_fat_pct / 100


def lean_mass(weight_kg, body_fat_pct):
    return weight_kg - fat_mass(weight_kg, body_fat_pct)


def ffmi(lean_kg, height_cm):
    return lean_kg / (height_cm / 100) ** 2


def normalized_ffmi(lean_kg, height_cm):
    return ffmi(lean_kg, height_cm) + 6.1 * (1.8 - height_cm / 100)


def ffmi_grade(sex, normalized):
    limits = (18, 20, 22, 25) if sex == "male" else (14, 16, 18, 21)
    return ("偏低", "一般", "较好", "很好", "极高")[bisect_right(limits, normalized)]


def bmi(weight_kg, height_cm):
    return weight_kg / (height_cm / 100) ** 2


def bmi_grade(value):
    return ("偏瘦", "正常", "超重", "肥胖")[bisect_right((18.5, 24, 28), value)]


def waist_height_ratio(waist_cm, height_cm):
    return waist_cm / height_cm


def waist_hip_ratio(waist_cm, hip_cm):
    return waist_cm / hip_cm


def waist_height_grade(value):
    return "偏高" if value >= 0.5 else "正常"


def waist_hip_grade(sex, value):
    return "偏高" if value >= (0.90 if sex == "male" else 0.85) else "正常"
