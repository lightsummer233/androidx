#!/usr/bin/env python3
"""Build mingwX64-only AndroidX artifacts and assemble redirect root modules.

For each configured library group (DataStore, SQLite, Room 3):
  - Only the `mingwX64` target is compiled and staged locally from the
    corresponding release branch (e.g. `datastore-1.3.0`, `sqlite-2.7.1`,
    `room3-3.0.3`).
  - Official root `.module`, `.pom`, metadata `.jar`, sources, and stub `.aar`
    are fetched from Google Maven.
  - All non-mingwX64 variants stay redirected via `available-at` to Google's
    official `androidx.*` artifacts.
  - `mingwX64` variants point to `moe.awainatsu.androidx.*:<artifact>-mingwx64`.
  - `META-INF/kotlin-project-structure-metadata.json` in the root metadata jar
    is patched to include `mingwX64ApiElements` and rewrite managed-group
    `moduleDependency` entries.
"""

from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = TOOLS_ROOT / "modules.json"
DEFAULT_STAGE = Path(tempfile.gettempdir()) / "ax-mingw"
CENTRAL_API = "https://central.sonatype.com/api/v1/publisher"
POM_NS = "http://maven.apache.org/POM/4.0.0"
POM_NS_MAP = {"m": POM_NS}

ET.register_namespace("", POM_NS)


def load_config(config_path: Path = DEFAULT_CONFIG) -> dict[str, Any]:
    return json.loads(config_path.read_text(encoding="utf-8"))


def managed_group_map(config: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """Returns {upstream_group: (target_group, target_version)}."""
    prefix = config["groupPrefix"]
    return {
        lib["upstreamGroup"]: (prefix + lib["upstreamGroup"], lib["version"])
        for lib in config["libraries"].values()
    }


def artifact_name(gradle_path: str) -> str:
    return gradle_path.rsplit(":", 1)[1]


def file_hashes(data: bytes) -> dict[str, str]:
    return {
        "md5": hashlib.md5(data).hexdigest(),
        "sha1": hashlib.sha1(data).hexdigest(),
        "sha256": hashlib.sha256(data).hexdigest(),
        "sha512": hashlib.sha512(data).hexdigest(),
    }


def write_with_checksums(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    for alg, digest in file_hashes(data).items():
        path.with_name(path.name + f".{alg}").write_text(digest, encoding="utf-8")


def download_cached(url: str, cache_path: Path) -> bytes:
    if cache_path.exists():
        return cache_path.read_bytes()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=60) as resp:
        data = resp.read()
    cache_path.write_bytes(data)
    return data


def rewrite_module_dependencies(
    deps: list[dict[str, Any]], group_map: dict[str, tuple[str, str]]
) -> None:
    for dep in deps:
        group = dep.get("group")
        if group in group_map:
            new_group, new_version = group_map[group]
            dep["group"] = new_group
            ver = dep.get("version")
            if isinstance(ver, dict):
                if "requires" in ver:
                    ver["requires"] = new_version
                if "strictly" in ver:
                    ver["strictly"] = new_version


def compute_mingw_source_sets(metadata: dict[str, Any]) -> list[str]:
    """Compute the source sets for mingwX64ApiElements from projectStructure."""
    ps = metadata["projectStructure"]
    by_name = {ss["name"]: ss for ss in ps.get("sourceSets", [])}
    if "nativeMain" in by_name:
        ordered: list[str] = []
        seen: set[str] = set()

        def visit(name: str) -> None:
            if name in seen:
                return
            seen.add(name)
            ordered.append(name)
            for parent in by_name.get(name, {}).get("dependsOn", []):
                visit(parent)

        visit("nativeMain")
        return ordered

    # Fallback: intersect linuxX64ApiElements without linux-specific source sets.
    for variant in ps.get("variants", []):
        if variant.get("name") == "linuxX64ApiElements":
            return [
                ss
                for ss in variant.get("sourceSet", [])
                if not ss.startswith("linux")
            ]
    return ["commonMain"]


def patch_metadata_jar(
    jar_bytes: bytes, group_map: dict[str, tuple[str, str]]
) -> bytes:
    """Patch META-INF/kotlin-project-structure-metadata.json inside root metadata jar."""
    meta_entry_name = "META-INF/kotlin-project-structure-metadata.json"
    in_buf = io.BytesIO(jar_bytes)
    out_buf = io.BytesIO()
    found_meta = False

    with zipfile.ZipFile(in_buf, "r") as zin, zipfile.ZipFile(
        out_buf, "w", zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            content = zin.read(info.filename)
            if info.filename == meta_entry_name:
                found_meta = True
                data = json.loads(content.decode("utf-8"))
                ps = data["projectStructure"]

                # Rewrite moduleDependency entries for managed groups.
                for ss in ps.get("sourceSets", []):
                    rewritten = []
                    for dep in ss.get("moduleDependency", []):
                        if ":" in dep:
                            g, m = dep.split(":", 1)
                            if g in group_map:
                                dep = f"{group_map[g][0]}:{m}"
                        rewritten.append(dep)
                    if "moduleDependency" in ss:
                        ss["moduleDependency"] = rewritten

                # Add mingwX64ApiElements variant if absent.
                variants = ps.setdefault("variants", [])
                if not any(v.get("name") == "mingwX64ApiElements" for v in variants):
                    mingw_sets = compute_mingw_source_sets(data)
                    variants.append(
                        {"name": "mingwX64ApiElements", "sourceSet": mingw_sets}
                    )
                    variants.sort(key=lambda v: v["name"])

                content = (json.dumps(data, indent=2) + "\n").encode("utf-8")

            new_info = zipfile.ZipInfo(info.filename, date_time=(2026, 1, 1, 0, 0, 0))
            new_info.compress_type = (
                zipfile.ZIP_STORED if info.is_dir() else zipfile.ZIP_DEFLATED
            )
            new_info.external_attr = info.external_attr
            zout.writestr(new_info, content)

    if not found_meta:
        raise RuntimeError(f"Missing {meta_entry_name} in metadata jar")
    return out_buf.getvalue()


def rewrite_pom_bytes(
    pom_bytes: bytes,
    new_group: str,
    group_map: dict[str, tuple[str, str]],
    rewrite_deps: bool,
) -> bytes:
    """Rewrite <groupId> (and optionally managed dependencies) in a Maven POM."""
    root = ET.fromstring(pom_bytes)
    group_el = root.find("m:groupId", POM_NS_MAP)
    if group_el is None:
        raise RuntimeError("POM is missing <groupId>")
    group_el.text = new_group

    if rewrite_deps:
        deps_el = root.find("m:dependencies", POM_NS_MAP)
        if deps_el is not None:
            for dep in deps_el.findall("m:dependency", POM_NS_MAP):
                dg = dep.find("m:groupId", POM_NS_MAP)
                dv = dep.find("m:version", POM_NS_MAP)
                if dg is not None and dg.text in group_map:
                    mapped_group, mapped_version = group_map[dg.text]
                    dg.text = mapped_group
                    if dv is not None:
                        dv.text = mapped_version

    if b"published-with-gradle-metadata" in pom_bytes:
        # Gradle's POM parser only recognizes the marker comment inside <project>.
        root.insert(0, ET.Comment(" do_not_remove: published-with-gradle-metadata "))

    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"


def assemble_module(
    upstream_group: str,
    target_group: str,
    module_name: str,
    version: str,
    upstream_repo_url: str,
    group_map: dict[str, tuple[str, str]],
    staged_mingw_repo: Path,
    cache_dir: Path,
    out_repo: Path,
) -> None:
    """Assemble both the redirect root module and the mingwX64 leaf module."""
    upstream_base_url = (
        upstream_repo_url.rstrip("/")
        + "/"
        + upstream_group.replace(".", "/")
        + f"/{module_name}/{version}/"
    )
    upstream_module_url = upstream_base_url + f"{module_name}-{version}.module"
    upstream_pom_url = upstream_base_url + f"{module_name}-{version}.pom"

    cache_prefix = cache_dir / upstream_group / module_name / version
    upstream_module_bytes = download_cached(
        upstream_module_url, cache_prefix / f"{module_name}-{version}.module"
    )
    upstream_pom_bytes = download_cached(
        upstream_pom_url, cache_prefix / f"{module_name}-{version}.pom"
    )
    upstream_module = json.loads(upstream_module_bytes.decode("utf-8"))

    # Locate staged mingwX64 leaf publication produced by Gradle.
    mingw_module_name = f"{module_name}-mingwx64"
    staged_leaf_dir = (
        staged_mingw_repo
        / Path(*upstream_group.split("."))
        / mingw_module_name
        / version
    )
    staged_leaf_module_path = staged_leaf_dir / f"{mingw_module_name}-{version}.module"
    if not staged_leaf_module_path.exists():
        raise FileNotFoundError(
            f"Staged mingwX64 module not found: {staged_leaf_module_path}"
        )

    out_root_dir = out_repo / Path(*target_group.split(".")) / module_name / version
    out_leaf_dir = (
        out_repo / Path(*target_group.split(".")) / mingw_module_name / version
    )
    if out_root_dir.exists():
        shutil.rmtree(out_root_dir)
    if out_leaf_dir.exists():
        shutil.rmtree(out_leaf_dir)

    # 1. Process and write the mingwX64 leaf module.
    leaf_module = json.loads(staged_leaf_module_path.read_text(encoding="utf-8"))
    leaf_module["component"]["group"] = target_group
    leaf_module["component"]["module"] = mingw_module_name
    leaf_module["component"]["version"] = version

    mingw_root_variants: list[dict[str, Any]] = []
    copied_leaf_files: set[str] = set()

    for variant in leaf_module.get("variants", []):
        rewrite_module_dependencies(variant.get("dependencies", []), group_map)
        for fentry in variant.get("files", []):
            fname = fentry["url"]
            src_file = staged_leaf_dir / fname
            if not src_file.exists():
                raise FileNotFoundError(f"Missing staged leaf file: {src_file}")
            if fname not in copied_leaf_files:
                data = src_file.read_bytes()
                write_with_checksums(out_leaf_dir / fname, data)
                hashes = file_hashes(data)
                fentry["size"] = len(data)
                fentry.update(hashes)
                copied_leaf_files.add(fname)

        # Build the corresponding available-at variant entry for the root .module.
        vname = variant["name"]
        pub_vname = vname if vname.endswith("-published") else f"{vname}-published"
        mingw_root_variants.append(
            {
                "name": pub_vname,
                "attributes": copy.deepcopy(variant.get("attributes", {})),
                "available-at": {
                    "url": f"../../{mingw_module_name}/{version}/{mingw_module_name}-{version}.module",
                    "group": target_group,
                    "module": mingw_module_name,
                    "version": version,
                },
            }
        )

    staged_leaf_pom_path = staged_leaf_dir / f"{mingw_module_name}-{version}.pom"
    leaf_pom_bytes = rewrite_pom_bytes(
        staged_leaf_pom_path.read_bytes(),
        new_group=target_group,
        group_map=group_map,
        rewrite_deps=True,
    )
    write_with_checksums(
        out_leaf_dir / f"{mingw_module_name}-{version}.pom", leaf_pom_bytes
    )
    write_with_checksums(
        out_leaf_dir / f"{mingw_module_name}-{version}.module",
        (json.dumps(leaf_module, indent=2) + "\n").encode("utf-8"),
    )

    # 2. Process and write the redirect root module.
    root_module = copy.deepcopy(upstream_module)
    root_module["component"]["group"] = target_group
    root_module["component"]["module"] = module_name
    root_module["component"]["version"] = version

    new_variants: list[dict[str, Any]] = []
    downloaded_root_files: dict[str, bytes] = {}

    for variant in root_module.get("variants", []):
        attrs = variant.get("attributes", {})
        if attrs.get("org.jetbrains.kotlin.native.target") == "mingw_x64":
            continue

        if "available-at" in variant:
            # Keep pointing to Google's official artifact, using an absolute URL.
            avail = variant["available-at"]
            avail["url"] = urllib.parse.urljoin(upstream_module_url, avail["url"])
            new_variants.append(variant)
            continue

        # Root-hosted variant (metadataApiElements, metadataSourcesElements, etc.)
        rewrite_module_dependencies(variant.get("dependencies", []), group_map)
        for fentry in variant.get("files", []):
            fname = fentry["url"]
            if fname not in downloaded_root_files:
                raw = download_cached(
                    upstream_base_url + fname, cache_prefix / fname
                )
                if (
                    variant.get("name") == "metadataApiElements"
                    and fname.endswith(".jar")
                ):
                    raw = patch_metadata_jar(raw, group_map)
                downloaded_root_files[fname] = raw
                write_with_checksums(out_root_dir / fname, raw)

            data = downloaded_root_files[fname]
            hashes = file_hashes(data)
            fentry["size"] = len(data)
            fentry.update(hashes)

        new_variants.append(variant)

    new_variants.extend(mingw_root_variants)
    root_module["variants"] = new_variants

    # Rewrite root POM (keep default-platform dependency pointing to official androidx.*).
    root_pom_bytes = rewrite_pom_bytes(
        upstream_pom_bytes,
        new_group=target_group,
        group_map=group_map,
        rewrite_deps=False,
    )
    write_with_checksums(
        out_root_dir / f"{module_name}-{version}.pom", root_pom_bytes
    )

    # If the root POM uses `aar` packaging (AndroidX KMP anchor stub AAR), copy it too.
    pom_xml = ET.fromstring(root_pom_bytes)
    packaging_el = pom_xml.find("m:packaging", POM_NS_MAP)
    if packaging_el is not None and packaging_el.text == "aar":
        stub_aar_name = f"{module_name}-{version}.aar"
        stub_aar_bytes = download_cached(
            upstream_base_url + stub_aar_name, cache_prefix / stub_aar_name
        )
        write_with_checksums(out_root_dir / stub_aar_name, stub_aar_bytes)

    write_with_checksums(
        out_root_dir / f"{module_name}-{version}.module",
        (json.dumps(root_module, indent=2) + "\n").encode("utf-8"),
    )


def validate_repository(
    repo_dir: Path, config: dict[str, Any], selected_libs: list[str]
) -> list[str]:
    """Validate checksums, metadata JSON, redirects, and dependency closure."""
    group_map = managed_group_map(config)
    upstream_base = config["upstreamRepoUrl"].rstrip("/") + "/"
    validated: list[str] = []

    for lib_name in selected_libs:
        lib = config["libraries"][lib_name]
        up_group = lib["upstreamGroup"]
        target_group = config["groupPrefix"] + up_group
        version = lib["version"]

        for gradle_path in lib["modules"]:
            mod_name = artifact_name(gradle_path)
            root_dir = repo_dir / Path(*target_group.split(".")) / mod_name / version
            leaf_name = f"{mod_name}-mingwx64"
            leaf_dir = repo_dir / Path(*target_group.split(".")) / leaf_name / version

            root_mod_path = root_dir / f"{mod_name}-{version}.module"
            leaf_mod_path = leaf_dir / f"{leaf_name}-{version}.module"
            root_pom_path = root_dir / f"{mod_name}-{version}.pom"
            leaf_pom_path = leaf_dir / f"{leaf_name}-{version}.pom"
            assert root_mod_path.is_file(), f"Missing {root_mod_path}"
            assert leaf_mod_path.is_file(), f"Missing {leaf_mod_path}"
            assert b"published-with-gradle-metadata" in root_pom_path.read_bytes(), (
                f"Missing Gradle metadata marker in {root_pom_path}"
            )
            assert b"published-with-gradle-metadata" in leaf_pom_path.read_bytes(), (
                f"Missing Gradle metadata marker in {leaf_pom_path}"
            )

            root_mod = json.loads(root_mod_path.read_text(encoding="utf-8"))
            leaf_mod = json.loads(leaf_mod_path.read_text(encoding="utf-8"))

            assert root_mod["component"]["group"] == target_group
            assert root_mod["component"]["module"] == mod_name
            assert root_mod["component"]["version"] == version
            assert leaf_mod["component"]["group"] == target_group
            assert leaf_mod["component"]["module"] == leaf_name
            assert leaf_mod["component"]["version"] == version

            has_mingw_redirect = False
            has_upstream_redirect = False
            for v in root_mod["variants"]:
                attrs = v.get("attributes", {})
                if "available-at" in v:
                    avail = v["available-at"]
                    if attrs.get("org.jetbrains.kotlin.native.target") == "mingw_x64":
                        has_mingw_redirect = True
                        assert avail["group"] == target_group
                        assert avail["module"] == leaf_name
                        assert avail["version"] == version
                    else:
                        has_upstream_redirect = True
                        assert avail["group"] == up_group
                        assert avail["url"].startswith(upstream_base)
                else:
                    for dep in v.get("dependencies", []):
                        assert dep["group"] not in group_map, (
                            f"Unrewritten managed dep {dep} in {root_mod_path}"
                        )
                    for fentry in v.get("files", []):
                        fpath = root_dir / fentry["url"]
                        assert fpath.is_file(), f"Missing {fpath}"
                        data = fpath.read_bytes()
                        assert len(data) == fentry["size"]
                        assert hashlib.sha256(data).hexdigest() == fentry["sha256"]
                        if (
                            v["name"] == "metadataApiElements"
                            and fentry["url"].endswith(".jar")
                        ):
                            with zipfile.ZipFile(fpath, "r") as zf:
                                meta = json.loads(
                                    zf.read(
                                        "META-INF/kotlin-project-structure-metadata.json"
                                    ).decode("utf-8")
                                )
                            vnames = {
                                mv["name"]
                                for mv in meta["projectStructure"]["variants"]
                            }
                            assert "mingwX64ApiElements" in vnames, (
                                f"Missing mingwX64ApiElements in {fpath}"
                            )

            assert has_mingw_redirect, f"No mingwX64 variant in {root_mod_path}"
            assert has_upstream_redirect, f"No upstream redirects in {root_mod_path}"

            for v in leaf_mod["variants"]:
                for dep in v.get("dependencies", []):
                    assert dep["group"] not in group_map, (
                        f"Unrewritten managed dep {dep} in {leaf_mod_path}"
                    )
                for fentry in v.get("files", []):
                    fpath = leaf_dir / fentry["url"]
                    assert fpath.is_file(), f"Missing {fpath}"
                    data = fpath.read_bytes()
                    assert len(data) == fentry["size"]
                    assert hashlib.sha256(data).hexdigest() == fentry["sha256"]

            validated.append(f"{target_group}:{mod_name}:{version}")
            validated.append(f"{target_group}:{leaf_name}:{version}")

    return validated


def stage_mingw_for_lib(
    lib_name: str,
    config: dict[str, Any],
    androidx_repo: Path,
    stage_dir: Path,
    source_dir: Path | None = None,
    run_tests: bool = False,
) -> None:
    """Compile and stage only mingwX64 leaf publications for one library group."""
    lib = config["libraries"][lib_name]
    branch = lib["branch"]
    staged_mingw_repo = stage_dir / "staged-mingw"
    staged_mingw_repo.mkdir(parents=True, exist_ok=True)

    created_worktree = False
    if source_dir is None:
        wt_dir = stage_dir / "wt" / lib_name
        if wt_dir.exists():
            subprocess.run(
                ["git", "-C", str(androidx_repo), "worktree", "remove", "--force", str(wt_dir)],
                check=False,
            )
            if wt_dir.exists():
                shutil.rmtree(wt_dir)
        subprocess.run(["git", "-C", str(androidx_repo), "worktree", "prune"], check=False)
        wt_dir.parent.mkdir(parents=True, exist_ok=True)
        print(f"[{lib_name}] Creating git worktree for {branch} at {wt_dir}...", flush=True)
        subprocess.run(
            [
                "git",
                "-c",
                "core.longpaths=true",
                "-C",
                str(androidx_repo),
                "worktree",
                "add",
                "--detach",
                str(wt_dir),
                branch,
            ],
            check=True,
        )
        source_dir = wt_dir
        created_worktree = True

    try:
        playground_dir = source_dir / lib["playgroundDir"]
        gradlew = playground_dir / ("gradlew.bat" if os.name == "nt" else "gradlew")
        init_script = TOOLS_ROOT / "scripts" / "stage-repo.init.gradle"

        tasks = [
            f"{m}:publishMingwX64PublicationToStagingRepository"
            for m in lib["modules"]
        ]
        if run_tests:
            tasks = [f"{m}:mingwX64Test" for m in lib["modules"]] + tasks

        env = os.environ.copy()
        if not env.get("ANDROID_HOME"):
            default_sdk = Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk"
            if default_sdk.exists():
                env["ANDROID_HOME"] = str(default_sdk)
        # Keep AndroidX's out dir cleanly inside stage_dir so it never spills to D:\.
        env["OUT_DIR"] = str(stage_dir / "gradle-out" / lib_name)

        cmd = [
            str(gradlew),
            "--init-script",
            str(init_script),
            "--dependency-verification=off",
            f"-PstagingRepoDir={staged_mingw_repo}",
            "--console=plain",
            *tasks,
        ]
        print(f"[{lib_name}] Running Gradle: {' '.join(cmd)}", flush=True)
        subprocess.run(cmd, cwd=str(playground_dir), env=env, check=True)
    finally:
        if created_worktree:
            print(f"[{lib_name}] Cleaning up git worktree {source_dir}...", flush=True)
            subprocess.run(
                [
                    "git",
                    "-c",
                    "core.longpaths=true",
                    "-C",
                    str(androidx_repo),
                    "worktree",
                    "remove",
                    "--force",
                    str(source_dir),
                ],
                check=False,
            )
            subprocess.run(["git", "-C", str(androidx_repo), "worktree", "prune"], check=False)


def assemble_libs(
    selected_libs: list[str], config: dict[str, Any], stage_dir: Path
) -> None:
    group_map = managed_group_map(config)
    upstream_url = config["upstreamRepoUrl"]
    staged_mingw_repo = stage_dir / "staged-mingw"
    cache_dir = stage_dir / "upstream-cache"
    out_repo = stage_dir / "repository"

    work_items = []
    for lib_name in selected_libs:
        lib = config["libraries"][lib_name]
        up_group = lib["upstreamGroup"]
        target_group = config["groupPrefix"] + up_group
        version = lib["version"]
        for m in lib["modules"]:
            work_items.append((up_group, target_group, artifact_name(m), version))

    def _run(item: tuple[str, str, str, str]) -> str:
        up_group, target_group, mod_name, version = item
        assemble_module(
            upstream_group=up_group,
            target_group=target_group,
            module_name=mod_name,
            version=version,
            upstream_repo_url=upstream_url,
            group_map=group_map,
            staged_mingw_repo=staged_mingw_repo,
            cache_dir=cache_dir,
            out_repo=out_repo,
        )
        return f"{target_group}:{mod_name}:{version}"

    with ThreadPoolExecutor(max_workers=4) as pool:
        for coord in pool.map(_run, work_items):
            print(f"Assembled {coord}", flush=True)


def publish_to_maven_local(
    repo_dir: Path, maven_local: Path | None = None
) -> int:
    dest_root = maven_local or (Path.home() / ".m2" / "repository")
    count = 0
    for src in repo_dir.rglob("*"):
        if src.is_file():
            rel = src.relative_to(repo_dir)
            dest = dest_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            count += 1
    return count


def make_empty_jar() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            zipfile.ZipInfo("META-INF/MANIFEST.MF", date_time=(2026, 1, 1, 0, 0, 0)),
            "Manifest-Version: 1.0\n",
        )
    return buf.getvalue()


def create_central_bundle(
    stage_dir: Path,
    config: dict[str, Any],
    selected_libs: list[str],
    sign: bool = False,
) -> Path:
    """Create a Maven Central Portal upload bundle (.zip) with optional GPG signatures."""
    repo_dir = stage_dir / "repository"
    artifacts = validate_repository(repo_dir, config, selected_libs)

    # Ensure every publication directory has a -javadoc.jar for Maven Central compliance.
    empty_javadoc = make_empty_jar()
    for pom in repo_dir.rglob("*.pom"):
        javadoc = pom.with_name(pom.stem + "-javadoc.jar")
        if not javadoc.exists():
            write_with_checksums(javadoc, empty_javadoc)

    bundle_name = f"androidx-mingw-{'-'.join(selected_libs)}-central.zip"
    bundle_path = stage_dir / bundle_name
    hashes: dict[str, str] = {}

    files = sorted(
        f
        for f in repo_dir.rglob("*")
        if f.is_file() and f.suffix not in (".md5", ".sha1", ".sha256", ".sha512", ".asc")
    )

    with tempfile.TemporaryDirectory() as gpg_home:
        if sign:
            subprocess.run(
                ["gpg", "--homedir", gpg_home, "--batch", "--import"],
                input=os.environ["MAVEN_GPG_KEY_ARMOR"],
                text=True,
                check=True,
                capture_output=True,
            )
        with zipfile.ZipFile(bundle_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in files:
                rel = f.relative_to(repo_dir).as_posix()
                data = f.read_bytes()
                zf.writestr(rel, data)
                f_hashes = file_hashes(data)
                hashes[rel] = f_hashes["sha256"]
                for alg in ("md5", "sha1"):
                    zf.writestr(f"{rel}.{alg}", f_hashes[alg])
                if sign:
                    sig_file = Path(gpg_home) / "artifact.asc"
                    subprocess.run(
                        [
                            "gpg",
                            "--homedir",
                            gpg_home,
                            "--batch",
                            "--yes",
                            "--pinentry-mode",
                            "loopback",
                            "--passphrase-fd",
                            "0",
                            "--local-user",
                            os.environ["MAVEN_GPG_KEY_ID"],
                            "--armor",
                            "--detach-sign",
                            "--output",
                            str(sig_file),
                            str(f),
                        ],
                        input=os.environ.get("MAVEN_GPG_KEY_PASSWORD", ""),
                        text=True,
                        check=True,
                        capture_output=True,
                    )
                    zf.writestr(f"{rel}.asc", sig_file.read_bytes())

    manifest = {
        "publishable": sign,
        "libraries": {k: config["libraries"][k] for k in selected_libs},
        "artifacts": artifacts,
        "files": hashes,
        "bundle": bundle_name,
        "bundleSha256": hashlib.sha256(bundle_path.read_bytes()).hexdigest(),
    }
    (stage_dir / "release-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Created Central bundle ({len(artifacts)} publications): {bundle_path}")
    return bundle_path


def upload_central(stage_dir: Path, deployment_id: str | None = None) -> None:
    manifest = json.loads((stage_dir / "release-manifest.json").read_text(encoding="utf-8"))
    if not manifest.get("publishable"):
        raise RuntimeError("Bundle is unsigned; run `bundle --sign` first.")
    bundle_bytes = (stage_dir / manifest["bundle"]).read_bytes()
    assert hashlib.sha256(bundle_bytes).hexdigest() == manifest["bundleSha256"]

    token = base64.b64encode(
        f"{os.environ['MAVEN_CENTRAL_USERNAME']}:{os.environ['MAVEN_CENTRAL_PASSWORD']}".encode()
    ).decode()
    headers = {"Authorization": f"Bearer {token}"}
    receipt = stage_dir / "central-deployment.json"

    if not deployment_id and receipt.exists():
        prev = json.loads(receipt.read_text(encoding="utf-8"))
        assert prev["bundleSha256"] == manifest["bundleSha256"]
        deployment_id = prev["deploymentId"]

    if not deployment_id:
        boundary = uuid.uuid4().hex
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="bundle"; '
            f'filename="{manifest["bundle"]}"\r\nContent-Type: application/zip\r\n\r\n'
        ).encode() + bundle_bytes + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(
            f"{CENTRAL_API}/upload?publishingType=AUTOMATIC",
            data=body,
            headers={**headers, "Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=300) as resp:
            deployment_id = resp.read().decode().strip().strip('"')
        receipt.write_text(
            json.dumps({"deploymentId": deployment_id, "bundleSha256": manifest["bundleSha256"]}),
            encoding="utf-8",
        )

    deadline = time.monotonic() + 3600
    while time.monotonic() < deadline:
        req = urllib.request.Request(
            f"{CENTRAL_API}/status?id={deployment_id}", headers=headers, method="POST"
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            status = json.load(resp)
        state = status["deploymentState"]
        print(f"Central {deployment_id}: {state}", flush=True)
        if state == "PUBLISHED":
            return
        if state == "FAILED":
            raise RuntimeError(json.dumps(status))
        time.sleep(30)
    raise RuntimeError(f"Deployment {deployment_id} timed out; resume with --deployment-id")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=("stage", "assemble", "validate", "publish-local", "bundle", "upload", "all-local"),
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--stage", type=Path, default=DEFAULT_STAGE)
    parser.add_argument(
        "--libs",
        default="all",
        help="Comma-separated library keys from modules.json (default: all)",
    )
    parser.add_argument(
        "--androidx-repo",
        type=Path,
        default=None,
        help="Path to local androidx git repo (used to create worktrees per branch)",
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=None,
        help="Use an already-checked-out androidx source directory (single-lib CI mode)",
    )
    parser.add_argument("--maven-local", type=Path, default=None)
    parser.add_argument("--run-tests", action="store_true")
    parser.add_argument("--sign", action="store_true")
    parser.add_argument("--deployment-id", default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    all_libs = list(config["libraries"].keys())
    selected_libs = (
        all_libs
        if args.libs == "all"
        else [k.strip() for k in args.libs.split(",") if k.strip()]
    )
    for k in selected_libs:
        if k not in config["libraries"]:
            raise SystemExit(f"Unknown library '{k}'. Available: {', '.join(all_libs)}")

    if args.command in ("stage", "all-local"):
        if args.source_dir is not None and len(selected_libs) != 1:
            raise SystemExit("--source-dir requires selecting exactly one library in --libs")
        repo_path = args.androidx_repo
        if args.source_dir is None and repo_path is None:
            raise SystemExit("Provide --androidx-repo (or --source-dir for single-lib builds)")
        for lib_name in selected_libs:
            stage_mingw_for_lib(
                lib_name=lib_name,
                config=config,
                androidx_repo=repo_path,
                stage_dir=args.stage,
                source_dir=args.source_dir,
                run_tests=args.run_tests,
            )

    if args.command in ("assemble", "all-local"):
        assemble_libs(selected_libs, config, args.stage)

    if args.command in ("validate", "publish-local", "all-local"):
        validated = validate_repository(args.stage / "repository", config, selected_libs)
        print(f"Validated {len(validated)} publications:")
        for coord in validated:
            print(f"  - {coord}")

    if args.command in ("publish-local", "all-local"):
        count = publish_to_maven_local(args.stage / "repository", args.maven_local)
        dest = args.maven_local or (Path.home() / ".m2" / "repository")
        print(f"Published {count} files to mavenLocal: {dest}")

    if args.command == "bundle":
        create_central_bundle(args.stage, config, selected_libs, sign=args.sign)

    if args.command == "upload":
        upload_central(args.stage, args.deployment_id)

    return 0


if __name__ == "__main__":
    sys.exit(main())
