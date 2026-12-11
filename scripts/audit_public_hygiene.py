"""Audit public Git blobs and pending source files without printing matched material."""
from collections import defaultdict
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import unicodedata
from urllib.parse import urlsplit


# Only the length, initial code point and digest of each private marker are public.
FINGERPRINTS = (
    (23567, 3, "1f438abec9a0a99b03b973b7e9716c319aa2bc85d4404aba831a4262046b5f9b"),
    (23567, 3, "b5cf9c99c58ebbe55bdbe4e1fe4130323935be9d0df8f8e6666595f603778195"),
    (23567, 3, "468212ae09ead35b8b6cdda52b56f9b52059df40fc8d076d4868228cd79c6ed5"),
    (34013, 5, "5078edeb219b6a1f4bc30a7abd3fe8a29a45a7e1d1f57c6005ca2df0dbc15cb9"),
    (22823, 3, "b9b8ac7e05f7fcbb5c148dda7a5801ef1f54629ed599f73f0013a0d8ab750c6b"),
    (26412, 2, "712074c660e5decad051374ff56a80f62b3662aabb9bba5b2ce6cec85a6668d2"),
    (32769, 2, "455c704e185fa0dee886d46372f77a82e7f699d7cac0ed8c5dc7291f071e8847"),
    (29233, 3, "13fc92f29c9d5f5d2b6c1235e727bbcbf8cb4da6ec954ccce9b537a2b504c094"),
    (30333, 2, "6c02ff09afcc0ce37d9717c565c810617be0d7de746004ce11c75915bee82f68"),
    (21476, 2, "1e9198e7471f67d62662f39ed8f4da83c8ce3e206f8d134ecd8c3c6e144b9f05"),
    (26647, 4, "6d17ab5ac29b69110f2876a16a7b8897cc813eff25e506d755779841ec48a0db"),
    (29483, 3, "e8107860ed94dc13656b33bdaaa7113fd805ba6785d58f7beec857bf2c4a78bd"),
    (25370, 4, "09fcbc392cdfdd925b46cd7fa7ff5d806af2fcb313b6ba517fb3cf543040d162"),
    (36196, 2, "a68977b66249bb786f73d02f9cdcdbaa1fae1cdfbb8d61899aa4b2fda056dced"),
    (22696, 4, "8f9031319734a1e418ed84e9ad69cf299470a58ac9ed5c48896a9d654641ea66"),
    (24358, 3, "5a31f83e04549a296d38f9371d47fc1f9a1f024db1c60adcd6e75e2944478902"),
    (30333, 2, "76edf07ecdcb0e84a5cc66597bfd934cc088988a92e985407b53750f1ad3a6cc"),
    (99, 11, "ccad0aa9a4c2bf5dae37529a4521d7a1f9e61a559e12e924721e4874825cf567"),
    (97, 6, "ea0c0c2f8df74c392e2744c5fd6a871d0fbf4e389df0f7e8a4aeb06d403aefb8"),
    (120, 11, "0c07dcd8af7fec66164322e7087e22ec59a03b04ec8d011c6e1110833c12f7c0"),
    (120, 10, "a011bdd46d54b729f57dd1894d1cc8ede45f27bc19c379e8cfc95cfc34c56a01"),
    (49, 13, "588e2d6e3eb72c41845754324940d1ce64f23de0949a4ea0260ab0611a36ddd5"),
    (47, 6, "0fe68e7a8a473efa10af8865b39e422ad3aaddba763b8a742bdaafd8305e11e2"),
)
WINDOWS = defaultdict(lambda: defaultdict(set))
for initial, length, digest in FINGERPRINTS:
    WINDOWS[chr(initial)][length].add(bytes.fromhex(digest))

KEY = re.compile(
    r"(?i)(?:\bsk-(?:[a-z0-9_-]{12,})|\bgh[pousr]_[a-z0-9]{16,}"
    r"|\bgithub_pat_[a-z0-9_]{20,}|\bAIza[\w-]{30,}|\bAKIA[A-Z0-9]{16}"
    r"|\bhf_[a-z0-9]{20,}|\bxox[baprs]-[a-z0-9-]{20,}"
    r"|-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"
    r"|\bBearer\s+[A-Za-z0-9._~-]{20,}"
    r"""|(?:api[_-]?key|chat_key|media_key|bot_token|access_token|client_secret)["']?\s*[:=]\s*["']?[A-Za-z0-9._~+/=-]{16,}(?=["'\s,;}]|$))"""
)
ACCOUNT = re.compile(
    r"""(?ix)(?:(?:\b(?:qq|user_id|self_id|group_id|owner(?:_qq)?|groups|bot_ids)\b|群号|账号|帐号|主人号)"""
    r"""[\s"'=:：,\[]*(?:号\s*)?[1-9][0-9]{4,11}(?![0-9]))"""
)
ACCOUNT_ARRAY = re.compile(r"""(?i)\b(?:groups|bot_ids)["']?\s*[:=]\s*\[([^\]\n]*)\]""")
EXTERNAL = re.compile(r"""(?i)(?<![\w:/])(?:https?:)?//(?:\[[a-f0-9:.]+\]|[a-z0-9.-]+)(?::\d+)?(?:/[^\s'"<>)\x60]*)?""")
FRONT = {".css", ".html", ".htm", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".svg", ".vue"}
SAFE_HOST = {"localhost", "127.0.0.1", "[::1]", "::1"}
XML_NAMESPACES = {"http://www.w3.org/2000/svg", "http://www.w3.org/1999/xlink",
                  "http://www.w3.org/1999/xhtml"}
SENSITIVE_ENDINGS = (".db", ".db-shm", ".db-wal", ".db-journal", ".sqlite", ".sqlite3",
                     ".env", ".pem", ".p12", ".pfx", ".key", ".exe", ".dll", ".zip")


def marker(line):
    text = unicodedata.normalize("NFKC", line).casefold().replace("\\", "/")
    for start, char in enumerate(text):
        if char not in WINDOWS:
            continue
        for size, values in WINDOWS[char].items():
            if sha256(text[start:start + size].encode()).digest() in values:
                return True
    return False


def text_issue(line, front=False):
    if marker(line):
        return "私有标记"
    if KEY.search(line):
        return "疑似密钥"
    if ACCOUNT.search(line) or any(re.search(r"(?<!\d)[1-9]\d{4,11}(?!\d)", a)
                                   for a in ACCOUNT_ARRAY.findall(line)):
        return "疑似具体账号"
    if front:
        for match in EXTERNAL.finditer(line):
            target = match.group()
            if target not in XML_NAMESPACES and urlsplit(target).hostname not in SAFE_HOST:
                return "外部前端资源"
    return ""


def path_issue(name):
    path = PurePosixPath(name.lower())
    if text_issue(name):
        return "文件名包含私有信息"
    if ("data" in path.parts or "backups" in path.parts or path.name == "credentials.dat"
            or path.name == ".env" or path.name.startswith(".env.")
            or path.name.endswith(SENSITIVE_ENDINGS)
            or re.match(r"stage[\d._-]+.*report", path.name)):
        return "私有数据或发行二进制"
    return ""


def inspect_blob(name, data):
    try:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            content = data.decode("utf-16")
        else:
            content = data.decode("utf-8-sig")
        if "\0" in content:
            return [(0, "不可审阅的二进制文件")]
    except UnicodeError:
        return [(0, "不可审阅的编码或二进制文件")]
    front = PurePosixPath(name).suffix.lower() in FRONT
    return [(number, issue) for number, line in enumerate(content.splitlines(), 1)
            if (issue := text_issue(line, front))]


def git(root, *args, data=None):
    return subprocess.run(["git", *args], cwd=root, input=data, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def index_blobs(root, hashes):
    if not hashes:
        return {}
    output = git(root, "cat-file", "--batch", data=b"".join(k + b"\n" for k in hashes))
    blobs = {}
    pos = 0
    for expected in hashes:
        end = output.index(b"\n", pos)
        oid, kind, size = output[pos:end].split()
        if oid != expected or kind != b"blob":
            raise ValueError("Git 索引对象类型异常")
        pos = end + 1
        blobs[oid] = output[pos:pos + int(size)]
        pos += int(size) + 1
    return blobs


def audit(root):
    root = Path(root).resolve()
    entries = defaultdict(list)
    for raw in git(root, "ls-files", "--stage", "-z").split(b"\0"):
        if raw:
            header, name = raw.split(b"\t", 1)
            mode, oid, _ = header.split()
            entries[name.decode("utf-8")].append((mode, oid))
    for raw in git(root, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0"):
        if raw:
            entries[raw.decode("utf-8")]
    hashes = sorted({oid for versions in entries.values() for mode, oid in versions
                     if mode in (b"100644", b"100755")})
    blobs = index_blobs(root, hashes)
    problems = []
    for name, versions in sorted(entries.items()):
        issue = path_issue(name)
        label = ("path#" + sha256(name.encode()).hexdigest()[:12]
                 if issue == "文件名包含私有信息" else name)
        if issue:
            problems.append((label, "路径", 0, issue))
        inspected = set()
        for mode, oid in versions:
            if mode not in (b"100644", b"100755"):
                problems.append((label, "索引", 0, "不可审阅的链接或子模块"))
                continue
            data = blobs[oid]
            problems.extend((label, "索引", n, why) for n, why in inspect_blob(name, data))
            inspected.add(data.replace(b"\r\n", b"\n"))
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            problems.append((label, "工作区", 0, "不可审阅的外部路径"))
        elif path.is_file():
            data = path.read_bytes()
            if data.replace(b"\r\n", b"\n") not in inspected:
                problems.extend((label, "工作区", n, why) for n, why in inspect_blob(name, data))
    return len(entries), problems


def main():
    root = Path(__file__).resolve().parents[1]
    try:
        count, problems = audit(root)
    except (OSError, ValueError, subprocess.CalledProcessError):
        print("Public hygiene audit could not read the complete Git inventory.", file=sys.stderr)
        return 2
    for name, source, number, why in problems:
        print(f"{name}:{number} [{source}] {why}")
    print(f"Public hygiene: {count} paths, {len(problems)} findings.")
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main())
