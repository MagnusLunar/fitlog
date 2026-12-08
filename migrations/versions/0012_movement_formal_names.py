"""动作库：内置动作改用正式名称，原名称放进别名

Revision ID: 0012
Revises: 0011
"""
import json
import re
import unicodedata
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

# 内置编号 → (原名称, 正式名称)。只改名称和别名，不重建表。
RENAMES: dict[str, tuple[str, str]] = {
    # 最早一版清单里 l14 叫"俯卧腿弯举"（与用户的"腿弯举"是同一个动作），后来改成坐姿版；要先于 u02 处理
    "l14": ("俯卧腿弯举", "坐姿腿弯举"),
    "u01": ("45°哈克深蹲", "器械哈克深蹲"),
    "u02": ("腿弯举", "俯卧腿弯举"),
    "u03": ("腿屈伸", "坐姿腿屈伸"),
    "u05": ("髋内收", "坐姿髋内收"),
    "u07": ("坐姿划船", "坐姿绳索划船"),
    "u08": ("胸托划船", "器械胸托划船"),
    "u09": ("蝴蝶机反向飞鸟", "坐姿器械反向飞鸟"),
    "u11": ("哑铃弯举", "哑铃二头弯举"),
    "u12": ("牧师椅弯举", "EZ杆牧师椅弯举"),
    "u13": ("器械推胸", "坐姿器械推胸"),
    "u14": ("哑铃推胸", "哑铃平板卧推"),
    "u15": ("蝴蝶机夹胸", "坐姿器械夹胸"),
    "u16": ("哑铃肩推", "坐姿哑铃推举"),
    "u20": ("坐姿腹肌机", "坐姿器械卷腹"),
    "u22": ("躺姿卷腹", "仰卧卷腹"),
    "c06": ("哑铃飞鸟", "哑铃平板飞鸟"),
    "c07": ("上斜哑铃飞鸟", "哑铃上斜飞鸟"),
    "c11": ("悍马机推胸", "挂片式器械推胸"),
    "c19": ("双杠臂屈伸（胸）", "双杠前倾臂屈伸"),
    "b03": ("辅助引体向上", "器械辅助引体向上"),
    "b09": ("直臂下压", "绳索直臂下压"),
    "b11": ("杠铃划船", "杠铃俯身划船"),
    "b12": ("反手杠铃划船", "杠铃反手俯身划船"),
    "b17": ("器械划船", "坐姿器械划船"),
    "b18": ("悍马机划船", "挂片式器械划船"),
    "b20": ("硬拉", "杠铃硬拉"),
    "s01": ("杠铃推举", "站姿杠铃推举"),
    "s06": ("器械推肩", "坐姿器械推肩"),
    "s16": ("倒立撑", "倒立俯卧撑"),
    "a03": ("锤式弯举", "哑铃锤式弯举"),
    "a05": ("集中弯举", "哑铃集中弯举"),
    "a07": ("器械弯举", "器械二头弯举"),
    "a08": ("绳索弯举", "绳索二头弯举"),
    "a10": ("蜘蛛弯举", "哑铃蜘蛛弯举"),
    "a11": ("反握弯举", "杠铃反握弯举"),
    "a12": ("贝氏弯举", "绳索贝氏弯举"),
    "a13": ("杠铃窄距卧推", "杠铃窄握卧推"),
    "a15": ("反手三头下压", "绳索反手三头下压"),
    "a16": ("单臂绳索下压", "绳索单臂三头下压"),
    "a29": ("悬垂", "单杠悬垂"),
    "l01": ("杠铃深蹲", "杠铃颈后深蹲"),
    "l02": ("杠铃前蹲", "杠铃颈前深蹲"),
    "l05": ("高脚杯深蹲", "哑铃高脚杯深蹲"),
    "l10": ("腿举", "45°腿举"),
    "l11": ("水平腿举", "坐姿水平腿举"),
    "l15": ("站姿单腿弯举", "站姿单腿腿弯举"),
    "l16": ("罗马尼亚硬拉", "杠铃罗马尼亚硬拉"),
    "l18": ("直腿硬拉", "杠铃直腿硬拉"),
    "l19": ("单腿罗马尼亚硬拉", "哑铃单腿罗马尼亚硬拉"),
    "l20": ("保加利亚分腿蹲", "哑铃保加利亚分腿蹲"),
    "l23": ("行进箭步蹲", "哑铃行进箭步蹲"),
    "l25": ("反向箭步蹲", "哑铃后撤箭步蹲"),
    "l29": ("北欧挺", "北欧腿弯举"),
    "l31": ("站姿提踵", "器械站姿提踵"),
    "l32": ("坐姿提踵", "器械坐姿提踵"),
    "l36": ("相扑深蹲", "哑铃相扑深蹲"),
    "g12": ("蚌式开合", "弹力带蚌式开合"),
    "g13": ("驴踢腿", "跪姿后踢腿"),
    "g16": ("45°山羊挺身（臀）", "45°臀部山羊挺身"),
    "k07": ("罗马椅举腿", "罗马椅屈膝举腿"),
    "k08": ("绳索卷腹", "跪姿绳索卷腹"),
    "k12": ("死虫", "死虫式"),
    "k17": ("帕洛夫推", "绳索帕洛夫推"),
    "f11": ("借力推举", "杠铃借力推举"),
    "f13": ("农夫行走", "哑铃农夫行走"),
    "f15": ("壶铃高脚杯深蹲推举", "壶铃火箭推"),
}

# 原名称是另一个动作的正式名称，不能留作别名
NO_OLD_ALIAS = {"l14"}
# 最早一版清单里这几个英文名不准（用户 2026-11-17 指出腿弯举是俯卧的）
EN_FIXES: dict[str, tuple[str, str]] = {
    "u02": ("Seated Leg Curl", "Lever Lying Leg Curl"),
    "u03": ("Leg Extension", "Lever Seated Leg Extension"),
    "u20": ("Seated Ab Crunch Machine", "Lever Seated Crunch"),
    "l14": ("Lying Leg Curl", "Seated Leg Curl"),
}
SEED = Path(__file__).resolve().parents[2] / "app" / "seed" / "movements.json"
_SPACES = re.compile(r"\s+")


def _norm(text: str) -> str:
    """与 app/core/matching.py 的 norm_name 相同。"""
    return _SPACES.sub("", unicodedata.normalize("NFKC", text or "")).lower()


def _rename(conn, renames: dict[str, tuple[str, str]]) -> None:
    for key, (old, new) in renames.items():
        row = conn.execute(sa.text("SELECT id, name_norm FROM movements WHERE builtin_key = :k"), {"k": key}).first()
        if row is None or row.name_norm != _norm(old):
            continue    # 已经是新名称（新装时 0011 直接写入了新名称），或者用户自己改过名：不动
        taken = conn.execute(sa.text("SELECT 1 FROM movements WHERE name_norm = :n AND id != :i"),
                             {"n": _norm(new), "i": row.id}).first()
        if taken is not None:
            continue    # 用户自建了同名动作：不改，避免重名
        conn.execute(sa.text("UPDATE movements SET name = :n, name_norm = :nn WHERE id = :i"),
                     {"n": new, "nn": _norm(new), "i": row.id})
        # 新名称不再作为别名；原名称加进别名（已有就不重复加）
        conn.execute(sa.text("DELETE FROM movement_aliases WHERE movement_id = :i AND alias_norm = :nn"),
                     {"i": row.id, "nn": _norm(new)})
        if key in NO_OLD_ALIAS:
            continue
        exists = conn.execute(sa.text("SELECT 1 FROM movement_aliases WHERE movement_id = :i AND alias_norm = :on"),
                              {"i": row.id, "on": _norm(old)}).first()
        if exists is None:
            conn.execute(sa.text("INSERT INTO movement_aliases (movement_id, alias, alias_norm) VALUES (:i, :a, :an)"),
                         {"i": row.id, "a": old, "an": _norm(old)})


def _top_up_aliases(conn) -> None:
    """按当前的内置清单补上缺少的别名（只增不删），名称和别名相同的不加。"""
    seed = json.loads(SEED.read_text(encoding="utf-8"))
    fields = seed["fields"]
    for values in seed["movements"]:
        r = dict(zip(fields, values))
        row = conn.execute(sa.text("SELECT id, name_norm FROM movements WHERE builtin_key = :k"), {"k": r["key"]}).first()
        if row is None:
            continue
        have = {a for (a,) in conn.execute(sa.text("SELECT alias_norm FROM movement_aliases WHERE movement_id = :i"),
                                           {"i": row.id})}
        for alias in filter(None, (a.strip() for a in r["aliases"].split("|"))):
            key = _norm(alias)
            if key in have or key == row.name_norm:
                continue
            conn.execute(sa.text("INSERT INTO movement_aliases (movement_id, alias, alias_norm) VALUES (:i, :a, :an)"),
                         {"i": row.id, "a": alias, "an": key})
            have.add(key)


def upgrade() -> None:
    conn = op.get_bind()
    _rename(conn, RENAMES)
    for key, (old, new) in EN_FIXES.items():
        conn.execute(sa.text("UPDATE movements SET name_en = :new WHERE builtin_key = :k AND name_en = :old"),
                     {"new": new, "k": key, "old": old})
    _top_up_aliases(conn)
    # 内置动作的别名不能是另一个动作的名称（最早一版里"腿弯举"带着别名"坐姿腿弯举"，现在那是另一个动作）
    conn.execute(sa.text(
        "DELETE FROM movement_aliases WHERE movement_id IN (SELECT id FROM movements WHERE source = 'builtin') "
        "AND EXISTS (SELECT 1 FROM movements m WHERE m.name_norm = movement_aliases.alias_norm "
        "AND m.id != movement_aliases.movement_id)"))


def downgrade() -> None:
    _rename(op.get_bind(), {key: (new, old) for key, (old, new) in RENAMES.items()})
