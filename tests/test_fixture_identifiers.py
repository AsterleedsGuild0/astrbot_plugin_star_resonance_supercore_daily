"""Static, field-aware fixture policy; never import or execute scanned test code."""

import ast
import base64
import binascii
import json
from pathlib import Path
import re

import pytest


# Keep these public synthetic samples in sync with docs/development.md.
NUMERIC_SAMPLES = {"10000000001", "10000000002", "1112123139"}
INVALID_IDS = {
    "", "abc", "12a", "not-a-group", "１２３", " 123 ", "other",
    "nobody", "mismatch", "missing", "not-a-member", "nope", "x",
    "fixture", "unregistered", "captain", "guest", "opted", "different",
    "another-role", "other-role", "unverified-gopenid", "another-account", "new",
    "other-openid", "DIFFERENT_GAME_OPENID", "owner/with?reserved",
    "1234567890123456789012345678",
}
OPENID_SAMPLES = {
    "OPENID_OTHER_99", "OPENID_VISIBLE_123", "issue59SyntheticOpenid",
    "synthetic-openid", "wx-sample", "wx_fictional_uid",
    "wx_synthetic_member_abcdefghi", "SYNTH_APP_ID", "wx5f5e2ad064dcdefc",
}
ROLE_SAMPLES = {
    "old_qq_role_b64", "stale_role_name_b64", "new_qq_role_b64",
    "FictionalRole", "虚构乙", "SYNTH_ROLE_1",
}
NAME_SAMPLES = set("""
QQ成员 QQ旧昵称 QQ队员 个人昵称 已核验队员 微信五号队员 成员乙 成员甲 无队超核成员
旧版成员 旧版队员甲 旧角色号 昵称乙 昵称甲 更新缓存昵称 未知丙 独立丙 独立成员乙
独立真红 签到机器人 超核甲 队友乙 队员乙 队长甲 非超核乙 别队群友 副群云雀
微信队员小五 群名片甲 路人 免打扰队员 副群队员 已签队员 待领<昵称> 微信小队成员
时段外队员 晚星 浮光 群内<昵称> 被艾特队员 退队队员 队员丁 队员丙 青岚
活动<昵称> 活动成员 登记名 原名 群远帆 活动远帆<
<测试账号> 微信扫码账号 群中小岚 群中晚星 群中青岚 队员未知 队员超核 队员非超核
小队成员甲 个人玩家乙
""".split())


def kind(field):
    """Only known identity fields, not arbitrary numbers (flow IDs/timestamps)."""
    key = re.sub(r"[^a-z0-9]", "", field.lower())
    if key.endswith("uuid"):
        return None
    if field == "CAPTAIN":
        return "qq"
    if key in {"rolename", "srolename"}:
        return "role_name"
    if key in {"roleid", "roleuid", "sroleid"}:
        return "role_id"
    if "openid" in key or key in {"wxaccount", "wxowner", "wxuid"}:
        return "openid"
    if key in {"teamid", "serverteamid", "serverid", "memberid", "selfmemberid"}:
        return "team_id"
    if key in {"groupid", "origingroupid", "group", "groupa", "groupb", "groupc", "othergroup", "unboundgroup"}:
        return "group_id"
    if key in {"nickname", "card", "grouplabel"}:
        return "name"
    if key in {"qq", "uid", "userid", "sender", "senderid", "owner", "groupowner", "altaccount", "spare", "reminderalt", "reminderwx", "memberingroup"} or key.endswith(("qq", "owner", "uid")):
        return "qq"
    return None


def allowed(value, category):
    if value is None or isinstance(value, bool):
        return True
    text = str(value)
    if text in INVALID_IDS:
        return True
    if category == "name":
        return text in NAME_SAMPLES or text.startswith(("虚构", "示例", "测试"))
    if category == "role_name":
        # Roles may be plain names or Base64(name[#UID]); check decoded fields too.
        try:
            decoded = base64.b64decode(text, validate=True).decode("utf-8")
        except (ValueError, UnicodeError, binascii.Error):
            decoded = text
        name, separator, uid = decoded.partition("#")
        return (name in ROLE_SAMPLES or name.startswith(("虚构", "SYNTH", "FAKE"))) and (not separator or allowed(uid, "role_id"))
    if category == "openid":
        return (
            text in OPENID_SAMPLES
            or text.startswith(("FAKE_", "SYNTHETIC_", "SYNTH_", "fictional-openid-"))
            or re.fullmatch(r"ABCDEF0{24}[0-9]{2}", text) is not None
            or re.fullmatch(r"oFICTITIOUS0{15}[0-9]{2}", text) is not None
            or re.fullmatch(r"(?:o(?:ActH5Uid(?:Confirmed)?|WebAuthOpenid(?:NoTeam)?|LoginOpenid)|wx(?:Synthetic(?:Member|Openid)|PersonalPathMember|RegisteredTeamMember))[0-9]+", text) is not None
            or allowed(text, "numeric_openid")
        )
    if not re.fullmatch(r"[0-9]+", text):
        if category == "team_id":
            return re.fullmatch(r"(?:m-?|t-?)[1-6]|srv-48|sample-server-team|fictional-(?:team|captain|other|pending)|local-sample|official|s[1-6]|s-[1-6]|server-sample|server-team", text) is not None
        if category == "qq":
            return text in OPENID_SAMPLES or (text.startswith(("oActH5Uid", "wxSynthetic", "wxPersonalPath", "wxRegisteredTeam")) and allowed(text, "openid"))
        if category == "group_id":
            return text in {"g1", "g2", "g3"}
        return category == "role_id" and text in ROLE_SAMPLES
    number = int(text)
    if category == "role_id":
        return 317801 <= number <= 317899 or 8800201 <= number <= 8800299 or 9900001 <= number <= 9900099 or number == 999999
    if category == "team_id":
        return (len(text) <= 4 and number <= 9999) or 71000 <= number <= 93999 or 990000 <= number <= 990999 or text in {"990000001", "88888", "888888", "888001", "880055", "99100", "99200"}
    if category == "numeric_openid":
        return text in {"1488", "1112123139"} or re.fullmatch(r"990{15,16}[0-9]{2}", text) is not None
    return len(text) <= 6 or re.fullmatch(r"990[0-9]{6,7}", text) is not None or (category == "qq" and text in NUMERIC_SAMPLES)


# Known positional identity arguments. Keyword arguments need no per-call entry.
POSITIONAL_FIELDS = {
    "At": {0: "qq"}, "CompAt": {0: "qq"},
    "get_team": {0: "team_id"}, "delete_team": {0: "team_id"},
    "join_team": {0: "team_id", 1: "qq"},
    "leave_team": {0: "team_id", 1: "qq"},
    "mark_done": {0: "team_id", 1: "qq"},
    "map_member": {0: "team_id", 1: "member_id", 2: "qq"},
    "bind_group": {1: "group_id"}, "unbind_group": {1: "group_id"},
    "is_bound": {1: "group_id"},
    "user_settings": {1: "qq"}, "update_user_settings": {1: "qq"},
    "set_failure_notify": {1: "qq"}, "set_supercore_reward_times": {1: "qq"},
    "record_supercore_identity": {1: "qq"}, "supercore_identity": {1: "qq"},
}
UNKNOWN = object()
# Embedded JSON/JavaScript objects and keyword-like header text, not whole-text numbers.
TEXT_FIELD = re.compile(r'''(?<![\w-])(?:["']?)([A-Za-z][\w-]*)(?:["']?)\s*[:=]\s*(?:"([^"\n]*)"|'([^'\n]*)'|([0-9]+)\b)''')
JSON_FIELD = re.compile(r'(?<=[{,])\s*("(?:\\.|[^"\\])*")\s*:\s*')


def text_fields(text):
    """Yield decoded JSON fields, or literal fields from embedded JS/header text."""
    try:
        json.loads(text)
    except (ValueError, TypeError):
        for match in TEXT_FIELD.finditer(text):
            value = next(value for value in match.groups()[1:] if value is not None)
            if "${" not in value and not text[match.end():].lstrip().startswith("+"):
                yield match.start(), match.group(1), value
    else:
        decoder = json.JSONDecoder()
        for match in JSON_FIELD.finditer(text):
            value, _ = decoder.raw_decode(text, match.end())
            yield match.start(1), json.loads(match.group(1)), value


def scan_source(source, filename):
    tree = ast.parse(source, filename=filename)
    bindings = {}
    errors = set()

    def literal(node, seen=frozenset()):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name) and node.id in bindings and node.id not in seen:
            return literal(bindings[node.id], seen | {node.id})
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return [literal(item, seen) for item in node.elts]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = literal(node.left, seen), literal(node.right, seen)
            if isinstance(left, (str, int)) and type(left) is type(right):
                return left + right
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"str", "int"} and len(node.args) == 1:
            value = literal(node.args[0], seen)
            if value is not UNKNOWN:
                try:
                    return str(value) if node.func.id == "str" else int(value)
                except (TypeError, ValueError):
                    pass
        return UNKNOWN

    # Resolve only unambiguous module-level constants, never execute fixture helpers.
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    bindings[target.id] = node.value

    def check(field, value, line):
        category = kind(field)
        if category and value is not UNKNOWN:
            if isinstance(value, (list, tuple)):
                for item in value:
                    check(field, item, line)
            elif isinstance(value, (str, int)) and not allowed(value, category):
                errors.add(f"{filename}:{line}: {field} 不符合虚构值约定")

    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            keys = {key.value for key in node.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)}
            identity_context = any(kind(key) for key in keys)
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    field = "nickname" if key.value in {"name", "label"} and identity_context else key.value
                    check(field, literal(value), value.lineno)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                field = target.id if isinstance(target, ast.Name) else None
                if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant):
                    field = target.slice.value
                if isinstance(field, str):
                    check(field, literal(node.value), node.lineno)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            args = node.args
            for arg, value in zip(args.posonlyargs + args.args, [None] * (len(args.posonlyargs + args.args) - len(args.defaults)) + args.defaults):
                if value is not None:
                    check(arg.arg, literal(value), value.lineno)
            for arg, value in zip(args.kwonlyargs, args.kw_defaults):
                if value is not None:
                    check(arg.arg, literal(value), value.lineno)
        elif isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg:
                    check(keyword.arg, literal(keyword.value), keyword.value.lineno)
            name = node.func.id if isinstance(node.func, ast.Name) else node.func.attr if isinstance(node.func, ast.Attribute) else ""
            for index, field in POSITIONAL_FIELDS.get(name, {}).items():
                if index < len(node.args):
                    check(field, literal(node.args[index]), node.args[index].lineno)
            if name == "parametrize" and len(node.args) >= 2:
                names, rows = literal(node.args[0]), node.args[1]
                if isinstance(names, str) and isinstance(rows, (ast.List, ast.Tuple)):
                    names = [name.strip() for name in names.split(",")]
                    for row in rows.elts:
                        cells = row.elts if isinstance(row, (ast.List, ast.Tuple)) and len(names) > 1 else [row]
                        for field, cell in zip(names, cells):
                            check(field, literal(cell), cell.lineno)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            for offset, field, value in text_fields(node.value):
                check(field, value, node.lineno + node.value.count("\n", 0, offset))
    return sorted(errors)


def scan_tree(root):
    errors = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or {"__pycache__", ".pytest_cache"} & set(path.parts) or path.resolve() == Path(__file__).resolve():
            continue
        if path.suffix == ".py":
            errors.extend(scan_source(path.read_text(encoding="utf-8"), str(path)))
        elif path.suffix == ".json":
            # JSON key/value locations use the same field matcher after syntax validation.
            text = path.read_text(encoding="utf-8")
            json.loads(text)
            for offset, field, value in text_fields(text):
                category = kind(field)
                values = value if isinstance(value, list) else [value]
                if category and any(isinstance(item, (str, int)) and not allowed(item, category) for item in values):
                    errors.append(f"{path}:{text.count(chr(10), 0, offset) + 1}: {field} 不符合虚构值约定")
        elif path.suffix not in {".pyc"}:
            errors.append(f"{path}:1: 未支持的夹具格式，请先扩展标识检查")
    return errors


def test_fixture_identifiers():
    errors = scan_tree(Path(__file__).parent)
    assert not errors, "\n".join(errors)


@pytest.mark.parametrize("source,field", [
    ('data = {"qq": "123456789"}', "qq"),
    ('FakeEvent(group_id="123456789")', "group_id"),
    ('At("123456789")', "qq"),
    ('OWNER = "123456789"\ndata = {"uid": OWNER}', "uid"),
    ('data["role_id"] = "123456789"', "role_id"),
    ('def event(sender="123456789"): pass', "sender"),
    ('@pytest.mark.parametrize("qq", ["123456789"])\ndef test_x(qq): pass', "qq"),
    ('script = \'const row = {owner_qq: "123456789"};\'', "owner_qq"),
    ('payload = \'{"gameOpenid": "0123456789ABCDEF0123456789ABCDEF"}\'', "gameOpenid"),
    ('data = {"role_name": "' + base64.b64encode("未约定姓名#123456789".encode()).decode() + '"}', "role_name"),
    ('data = {"role_name": "' + base64.b64encode("虚构甲#123456789".encode()).decode() + '"}', "role_name"),
    ('data = {"role_name": "' + base64.b64encode("未约定姓名#9900001".encode()).decode() + '"}', "role_name"),
])
def test_rejects_unreserved_identifiers(source, field):
    errors = scan_source(source, "sample.py")
    assert any(f": {field} " in error for error in errors)
    assert all("123456789" not in error and "未约定姓名" not in error for error in errors)


def test_timestamps_and_flow_ids_are_not_identifiers():
    assert not scan_source('data = {"timestamp": 1790000000, "flow_id": 522109, "qq": "990000001"}', "sample.py")


@pytest.mark.parametrize("value,category", [
    ("990000001", "qq"), ("990100001", "group_id"), ("990039", "team_id"),
    ("ABCDEF00000000000000000000000001", "openid"),
    ("oFICTITIOUS00000000000000001", "openid"),
    ("99000000000000000001", "openid"), ("9900001", "role_id"),
    ("6Jma5p6E5LmZIzk5MDAwMDE=", "role_name"),
])
def test_reserved_samples(value, category):
    assert allowed(value, category)


def test_json_fixture_and_unknown_format(tmp_path):
    path = tmp_path / "member.json"
    path.write_text('{\n  "qq": "123456789"\n}', encoding="utf-8")
    assert scan_tree(tmp_path) == [f"{path}:2: qq 不符合虚构值约定"]
    path.unlink()
    path = tmp_path / "member.csv"
    path.write_text("qq\n123456789", encoding="utf-8")
    assert scan_tree(tmp_path) == [f"{path}:1: 未支持的夹具格式，请先扩展标识检查"]


def test_json_escapes_and_nested_role_fields(tmp_path):
    path = tmp_path / "roles.json"
    path.write_text(json.dumps({"nested": {"role_name": "虚构甲", "role_id": "9900001"}}), encoding="utf-8")
    assert not scan_tree(tmp_path)
    path.write_text(json.dumps({"nested": {"role_name": "未约定姓名", "role_id": "123456789"}}), encoding="utf-8")
    errors = scan_tree(tmp_path)
    assert len(errors) == 2
    assert all("未约定姓名" not in error and "123456789" not in error for error in errors)


def test_generated_pytest_cache_is_not_a_fixture(tmp_path):
    cache = tmp_path / ".pytest_cache"
    cache.mkdir()
    (cache / "README.md").write_text("pytest generated cache", encoding="utf-8")
    assert not scan_tree(tmp_path)
