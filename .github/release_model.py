"""@file Build and optionally publish a verified CharMorph model archive."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile


REPOSITORIES = {
    "mb_female": "RandomAffect/CharMorph-MB-Lab-Female",
    "mb_male": "RandomAffect/CharMorph-MB-Lab-Male",
    "vitruvian": "RandomAffect/CharMorph-Vitruvian",
}
MODEL_DIRECTORIES = {
    "assets", "hairstyles", "joints", "morphs", "poses", "presets",
    "shared_lib", "textures", "tweaks", "weights",
}
MODEL_FILES = {
    "char.blend", "config.yaml", "drivers.json", "eyebrows.blend", "faces.npy",
    "hair.blend", "license", "license.txt", "readme.md", "rigs.blend",
}
MODEL_EXTENSIONS = {
    ".blend", ".exr", ".jpeg", ".jpg", ".json", ".md", ".npy", ".npz",
    ".png", ".tga", ".tif", ".tiff", ".txt", ".webp", ".yaml", ".yml",
}
LFS_VERSION = b"version https://git-lfs.github.com/spec/v1"
BLENDER_52_LTS_TAG = re.compile(r"blender-5\.2\.lts-dev\.[0-9]+")
VERSION_TAG = re.compile(r"v[0-9]+\.[0-9]+(?:\.[0-9]+)?(?:-[A-Za-z0-9][A-Za-z0-9.-]*)?")


def valid_release_tag(tag):
    """@return Whether the label is supported by the tagged release workflow."""
    return BLENDER_52_LTS_TAG.fullmatch(tag) is not None or VERSION_TAG.fullmatch(tag) is not None


def git(root, *args):
    return subprocess.check_output(("git", "-C", str(root), *args))


def model_entries(root, tree):
    """@return The allowed regular model files, ordered by their ZIP paths."""
    entries = {}
    spellings = {}
    for record in git(root, "ls-tree", "-rz", tree).split(b"\0")[:-1]:
        stat, raw_path = record.split(b"\t", 1)
        mode, _, oid = stat.decode("ascii").split()
        relative = raw_path.decode("utf-8")
        path = PurePosixPath(relative)
        if any(part.startswith(".") for part in path.parts):
            continue
        if len(path.parts) == 1:
            name = path.name.casefold()
            if name not in MODEL_FILES and not re.fullmatch(r"(?:bones|morphs_meta)(?:_\w+)?\.ya?ml", name):
                continue
        elif path.parts[0].casefold() not in MODEL_DIRECTORIES or path.suffix.casefold() not in MODEL_EXTENSIONS:
            continue
        if mode not in {"100644", "100755"}:
            raise ValueError(f"Model path is not a regular Git blob: {relative}")
        if path.is_absolute() or str(path) != relative or re.search(r'[\\:<>"|?*\x00-\x1f]', relative):
            raise ValueError(f"Invalid ZIP member path: {relative!r}")
        for prefix in (path, *path.parents[:-1]):
            spelling = str(prefix)
            previous = spellings.setdefault(spelling.casefold(), spelling)
            if previous != spelling:
                raise ValueError(f"Case collision between {previous!r} and {spelling!r}")
        entries[relative] = oid
    if not {"char.blend", "config.yaml"} <= entries.keys():
        raise ValueError("The selected tree does not contain char.blend and config.yaml")
    return sorted(entries.items())


def model_blob(root, relative, oid):
    """@return Exact Git blob bytes or the verified LFS payload from the checkout."""
    data = git(root, "cat-file", "blob", oid)
    if not data.startswith(LFS_VERSION):
        return data
    digest = re.search(rb"(?m)^oid sha256:([0-9a-f]{64})\r?$", data)
    size = re.search(rb"(?m)^size ([0-9]+)\r?$", data)
    if not digest or not size:
        raise ValueError(f"Malformed LFS pointer: {relative}")
    path = root / relative
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError(f"LFS payload must be a regular checkout file: {relative}")
    data = path.read_bytes()
    if len(data) != int(size[1]) or hashlib.sha256(data).hexdigest().encode() != digest[1]:
        raise ValueError(f"LFS payload does not match the selected tree: {relative}")
    if data.startswith(LFS_VERSION):
        raise ValueError(f"Unresolved LFS pointer: {relative}")
    return data


def package(root, tree, model, destination, tag=None):
    """@brief Write a deterministic ZIP, validate members and CRCs, and atomically publish the local file."""
    entries = model_entries(root, tree)
    destination.mkdir(parents=True, exist_ok=True)
    filename = f"{model}-{tag}.zip" if tag else f"{model}.zip"
    output = destination / filename
    expected_names = [f"{model}/{relative}" for relative, _ in entries]
    with tempfile.TemporaryDirectory(dir=destination) as work:
        pending = Path(work) / output.name
        with zipfile.ZipFile(pending, "w") as archive:
            archive.comment = f"{REPOSITORIES[model]} tree {tree}\n".encode("ascii")
            for (relative, oid), name in zip(entries, expected_names):
                info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive.writestr(info, model_blob(root, relative, oid),
                                 compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
        with zipfile.ZipFile(pending) as archive:
            if archive.namelist() != expected_names:
                raise ValueError(f"Unexpected ZIP members in {model}")
            bad = archive.testzip()
            if bad is not None:
                raise ValueError(f"ZIP integrity check failed for {bad}")
        pending.replace(output)
    with output.open("rb") as source:
        digest = "sha256:" + hashlib.file_digest(source, "sha256").hexdigest()
    print(f"{output} {len(entries)} files {output.stat().st_size} bytes {digest}", flush=True)
    return output, digest


class NoRedirect(HTTPRedirectHandler):
    """@brief Keep the release token on the explicitly requested GitHub endpoint."""

    def redirect_request(self, req, fp, code, msg, headers, new_url):
        return None


def api(token, method, url, *, payload=None, upload=None, allow_missing=False):
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "CharMorph-model-release",
        "X-GitHub-Api-Version": "2026-03-10",
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    if upload is not None:
        headers["Content-Type"] = "application/zip"
        headers["Content-Length"] = str(os.fstat(upload.fileno()).st_size)
        data = upload
    try:
        with build_opener(NoRedirect()).open(Request(url, data, headers, method=method), timeout=120) as response:
            return None if response.status == 204 else json.load(response)
    except HTTPError as error:
        with error:
            if allow_missing and error.code == 404:
                return None
            detail = error.read(1024).decode("utf-8", "replace")
        raise ValueError(f"GitHub API {method} {url} returned HTTP {error.code}: {detail}") from error


def find_by_name(token, url, field, value):
    """@return A tagged release or named asset, including later API pages."""
    page = 1
    while True:
        items = api(token, "GET", f"{url}?per_page=100&page={page}")
        for item in items:
            if item[field] == value:
                return item
        if len(items) < 100:
            return None
        page += 1


def publish(repo, tag, revision, output, digest, token):
    """@brief Upload verified bytes; reruns reuse them and recover empty upload placeholders."""
    lts_release = BLENDER_52_LTS_TAG.fullmatch(tag) is not None
    releases_url = f"https://api.github.com/repos/{repo}/releases"
    release = api(token, "GET", f"{releases_url}/tags/{quote(tag, safe='')}", allow_missing=True)
    if release is None:
        release = find_by_name(token, releases_url, "tag_name", tag)
    if release is None:
        release = api(token, "POST", releases_url, payload={
            "tag_name": tag, "target_commitish": revision, "name": tag,
            "draft": True, "prerelease": "-" in tag and not lts_release,
            "generate_release_notes": True,
        })
    release_url = f"{releases_url}/{int(release['id'])}"
    asset = find_by_name(token, f"{release_url}/assets", "name", output.name)
    if asset and asset["state"] == "starter" and asset["size"] == 0:
        api(token, "DELETE", f"{releases_url}/assets/{int(asset['id'])}")
        asset = None
    if asset is None:
        upload_url = f"https://uploads.github.com/repos/{repo}/releases/{int(release['id'])}/assets"
        with output.open("rb") as source:
            asset = api(token, "POST", f"{upload_url}?{urlencode({'name': output.name})}", upload=source)
    if asset["state"] != "uploaded" or asset["size"] != output.stat().st_size or asset.get("digest") != digest:
        raise ValueError(f"Release {tag} has an unverified or different {output.name}. Inspect it or use a new tag.")
    if release["draft"]:
        changes = {"draft": False}
        if lts_release:
            changes.update(prerelease=False, make_latest="true")
        api(token, "PATCH", release_url, payload=changes)
    print(asset["browser_download_url"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog="Exit status 0 on success, 1 on failure, 2 for invalid arguments.")
    parser.add_argument("--model", "-m", choices=REPOSITORIES, required=True)
    parser.add_argument("--revision", "-r", default="HEAD", help="Git revision or tree to package")
    parser.add_argument("--output-dir", "-o", type=Path, default=Path("dist"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--tag", help="Include this version label in a locally built ZIP filename")
    mode.add_argument("--publish", action="store_true", help="Publish to the version tag of the current GitHub Actions run")
    args = parser.parse_args()
    tag = args.tag
    if tag is not None and not valid_release_tag(tag):
        parser.error("--tag must use vMAJOR.MINOR[.PATCH][-suffix] or blender-5.2.lts-dev.N")

    root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").decode().strip()).resolve()
    revision = args.revision
    if args.publish:
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        tag = os.environ.get("GITHUB_REF_NAME", "")
        token = os.environ.get("GITHUB_TOKEN", "")
        if repo.casefold() != REPOSITORIES[args.model].casefold() or not token or not valid_release_tag(tag):
            parser.error("publishing requires the model's official GitHub Actions repository, token, and version tag")
        if os.environ.get("GITHUB_REF_TYPE") != "tag":
            parser.error("publishing requires a tag push")
        revision = git(root, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").decode().strip()
        if revision != git(root, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}").decode().strip():
            parser.error("selected revision does not match the release tag")
    tree = git(root, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{tree}}").decode().strip()
    output, digest = package(root, tree, args.model, args.output_dir, tag)
    if args.publish:
        publish(repo, tag, revision, output, digest, token)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        print(f"Model release failed: {error}", file=sys.stderr)
        sys.exit(1)
