#!/usr/bin/env python3
"""Unit tests for scripts/release.py."""

import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release  # noqa: E402


def make_fake_metadata_jar() -> bytes:
    meta = {
        "formatVersion": "0.3.3",
        "projectStructure": {
            "variants": [
                {"name": "androidApiElements", "sourceSet": ["commonMain", "nonWebMain"]},
                {
                    "name": "linuxX64ApiElements",
                    "sourceSet": ["linuxMain", "nativeMain", "nonWebMain", "commonMain"],
                },
            ],
            "sourceSets": [
                {
                    "name": "commonMain",
                    "dependsOn": [],
                    "moduleDependency": [
                        "androidx.room3:room3-common",
                        "androidx.sqlite:sqlite",
                        "org.jetbrains.kotlin:kotlin-stdlib",
                    ],
                },
                {"name": "nonWebMain", "dependsOn": ["commonMain"], "moduleDependency": []},
                {
                    "name": "nativeMain",
                    "dependsOn": ["nonWebMain", "commonMain"],
                    "moduleDependency": ["androidx.sqlite:sqlite-framework"],
                },
                {"name": "linuxMain", "dependsOn": ["nativeMain"], "moduleDependency": []},
            ],
        },
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "META-INF/kotlin-project-structure-metadata.json",
            json.dumps(meta, indent=2),
        )
        zf.writestr("commonMain/default/manifest", "unique_name=test\n")
    return buf.getvalue()


class ReleaseScriptTest(unittest.TestCase):
    def test_patch_metadata_jar_adds_mingw_and_rewrites_deps(self) -> None:
        raw = make_fake_metadata_jar()
        group_map = {
            "androidx.room3": ("moe.awainatsu.androidx.room3", "3.0.3"),
            "androidx.sqlite": ("moe.awainatsu.androidx.sqlite", "2.7.1"),
        }
        patched = release.patch_metadata_jar(raw, group_map)
        with zipfile.ZipFile(io.BytesIO(patched), "r") as zf:
            data = json.loads(
                zf.read("META-INF/kotlin-project-structure-metadata.json").decode("utf-8")
            )
        variants = {v["name"]: v["sourceSet"] for v in data["projectStructure"]["variants"]}
        self.assertIn("mingwX64ApiElements", variants)
        self.assertEqual(
            variants["mingwX64ApiElements"],
            ["nativeMain", "nonWebMain", "commonMain"],
        )
        by_ss = {s["name"]: s for s in data["projectStructure"]["sourceSets"]}
        self.assertEqual(
            by_ss["commonMain"]["moduleDependency"],
            [
                "moe.awainatsu.androidx.room3:room3-common",
                "moe.awainatsu.androidx.sqlite:sqlite",
                "org.jetbrains.kotlin:kotlin-stdlib",
            ],
        )
        self.assertEqual(
            by_ss["nativeMain"]["moduleDependency"],
            ["moe.awainatsu.androidx.sqlite:sqlite-framework"],
        )

    def test_assemble_and_validate_redirect_module(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            staged = tmp / "staged-mingw"
            cache = tmp / "cache"
            out = tmp / "repo"

            # Create fake staged mingwX64 leaf publication.
            leaf_dir = staged / "androidx" / "room3" / "room3-runtime-mingwx64" / "3.0.3"
            leaf_dir.mkdir(parents=True)
            klib_data = b"fake-klib-content"
            (leaf_dir / "room3-runtime-mingwx64-3.0.3.klib").write_bytes(klib_data)
            (leaf_dir / "room3-runtime-mingwx64-3.0.3.pom").write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<!-- do_not_remove: published-with-gradle-metadata -->
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>androidx.room3</groupId>
  <artifactId>room3-runtime-mingwx64</artifactId>
  <version>3.0.3</version>
  <dependencies>
    <dependency>
      <groupId>androidx.sqlite</groupId>
      <artifactId>sqlite</artifactId>
      <version>2.7.0</version>
    </dependency>
  </dependencies>
</project>
""",
                encoding="utf-8",
            )
            leaf_mod = {
                "formatVersion": "1.1",
                "component": {
                    "group": "androidx.room3",
                    "module": "room3-runtime-mingwx64",
                    "version": "3.0.3",
                },
                "variants": [
                    {
                        "name": "mingwX64ApiElements-published",
                        "attributes": {
                            "org.jetbrains.kotlin.platform.type": "native",
                            "org.jetbrains.kotlin.native.target": "mingw_x64",
                        },
                        "dependencies": [
                            {
                                "group": "androidx.sqlite",
                                "module": "sqlite",
                                "version": {"requires": "2.7.0"},
                            }
                        ],
                        "files": [
                            {
                                "name": "room3-runtime-mingwx64-3.0.3.klib",
                                "url": "room3-runtime-mingwx64-3.0.3.klib",
                                "size": len(klib_data),
                            }
                        ],
                    }
                ],
            }
            (leaf_dir / "room3-runtime-mingwx64-3.0.3.module").write_text(
                json.dumps(leaf_mod), encoding="utf-8"
            )

            # Fake upstream Google Maven responses.
            meta_jar = make_fake_metadata_jar()
            upstream_mod = {
                "formatVersion": "1.1",
                "component": {
                    "group": "androidx.room3",
                    "module": "room3-runtime",
                    "version": "3.0.3",
                },
                "variants": [
                    {
                        "name": "metadataApiElements",
                        "attributes": {"org.jetbrains.kotlin.platform.type": "common"},
                        "dependencies": [
                            {
                                "group": "androidx.sqlite",
                                "module": "sqlite",
                                "version": {"requires": "2.7.0"},
                            }
                        ],
                        "files": [
                            {
                                "name": "room3-runtime-metadata-3.0.3.jar",
                                "url": "room3-runtime-3.0.3.jar",
                                "size": len(meta_jar),
                            }
                        ],
                    },
                    {
                        "name": "jvmApiElements-published",
                        "attributes": {"org.jetbrains.kotlin.platform.type": "jvm"},
                        "available-at": {
                            "url": "../../room3-runtime-jvm/3.0.3/room3-runtime-jvm-3.0.3.module",
                            "group": "androidx.room3",
                            "module": "room3-runtime-jvm",
                            "version": "3.0.3",
                        },
                    },
                ],
            }
            upstream_pom = b"""<?xml version="1.0" encoding="UTF-8"?>
<!-- do_not_remove: published-with-gradle-metadata -->
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>androidx.room3</groupId>
  <artifactId>room3-runtime</artifactId>
  <version>3.0.3</version>
</project>
"""
            fake_downloads = {
                "https://dl.google.com/dl/android/maven2/androidx/room3/room3-runtime/3.0.3/room3-runtime-3.0.3.module": json.dumps(
                    upstream_mod
                ).encode("utf-8"),
                "https://dl.google.com/dl/android/maven2/androidx/room3/room3-runtime/3.0.3/room3-runtime-3.0.3.pom": upstream_pom,
                "https://dl.google.com/dl/android/maven2/androidx/room3/room3-runtime/3.0.3/room3-runtime-3.0.3.jar": meta_jar,
            }

            config = {
                "groupPrefix": "moe.awainatsu.",
                "upstreamRepoUrl": "https://dl.google.com/dl/android/maven2/",
                "libraries": {
                    "sqlite": {
                        "branch": "sqlite-2.7.1",
                        "upstreamGroup": "androidx.sqlite",
                        "version": "2.7.1",
                        "playgroundDir": "playground-projects/sqlite-playground",
                        "modules": [":sqlite:sqlite"],
                    },
                    "room3": {
                        "branch": "room3-3.0.3",
                        "upstreamGroup": "androidx.room3",
                        "version": "3.0.3",
                        "playgroundDir": "playground-projects/room-playground",
                        "modules": [":room3:room3-runtime"],
                    },
                },
            }

            def fake_dl(url: str, cache_path: Path) -> bytes:
                return fake_downloads[url]

            with mock.patch.object(release, "download_cached", side_effect=fake_dl):
                release.assemble_module(
                    upstream_group="androidx.room3",
                    target_group="moe.awainatsu.androidx.room3",
                    module_name="room3-runtime",
                    version="3.0.3",
                    upstream_repo_url=config["upstreamRepoUrl"],
                    group_map=release.managed_group_map(config),
                    staged_mingw_repo=staged,
                    cache_dir=cache,
                    out_repo=out,
                )

            validated = release.validate_repository(out, config, ["room3"])
            self.assertEqual(
                validated,
                [
                    "moe.awainatsu.androidx.room3:room3-runtime:3.0.3",
                    "moe.awainatsu.androidx.room3:room3-runtime-mingwx64:3.0.3",
                ],
            )


if __name__ == "__main__":
    unittest.main()
