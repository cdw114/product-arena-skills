"""Prepare a clean TeX working copy and rebuild an exported source package."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import re
import subprocess
import tempfile
import uuid


AUX_SUFFIXES = {
    ".aux", ".blg", ".out", ".toc", ".lof", ".lot", ".fls", ".fdb_latexmk",
    ".nav", ".snm", ".bcf", ".run.xml", ".synctex.gz",
}


@contextmanager
def build_scratch(parent, prefix):
    """Allocate one fresh directory under the job and clean it up on exit."""
    if os.name != "nt":
        with tempfile.TemporaryDirectory(dir=parent, prefix=prefix) as directory:
            yield Path(directory)
        return
    # Python's 0700 temp directory ACL can exclude the restricted TeX subprocess.
    # Inherit the designated workspace permissions, as for the rest of the job.
    directory = Path(parent) / (prefix + uuid.uuid4().hex[:16])
    directory.mkdir()
    try:
        yield directory
    finally:
        shutil.rmtree(directory)


def stage_sources(source, destination, job, backend, has_bib_sources=True):
    """Share the same working-directory layout between validation and replay."""
    def ignore(directory, names):
        excluded = {name for name in names if (Path(directory) / name).is_symlink()}
        for name in names:
            if (Path(directory) / name).is_file() and (
                any(name.lower().endswith(suffix) for suffix in AUX_SUFFIXES)
                or (backend != "none" and has_bib_sources and name.lower().endswith(".bbl"))
                or (Path(directory) == source and name in {job + ".pdf", job + ".log"})
            ):
                excluded.add(name)
        return excluded

    shutil.copytree(source, destination, ignore=ignore)


def build_env(directory, main_tex):
    """Add project root and main file's directory to TeX search paths when main is nested."""
    parent = Path(main_tex).parent if main_tex else Path("")
    if not str(parent) or str(parent) == ".":
        return None
    env = os.environ.copy()
    main_dir = str((Path(directory) / parent).resolve())
    root_dir = str(Path(directory).resolve())
    prefix = os.pathsep.join([main_dir, root_dir])
    for var in ("TEXINPUTS", "BIBINPUTS", "BSTINPUTS"):
        cur = env.get(var, "")
        val = prefix + os.pathsep + cur
        if not val.endswith(os.pathsep):
            val += os.pathsep
        env[var] = val
    return env


def has_pdf(path):
    if not path.is_file():
        return False
    with path.open("rb") as handle:
        return handle.read(5) == b"%PDF-"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="destination PDF (default: rebuilt.pdf in the package)")
    parser.add_argument("--check-report", type=Path, help="write measured rebuild facts as JSON")
    args = parser.parse_args()
    repro = Path(__file__).resolve().parent
    record = json.loads((repro / "versions.txt").read_text(encoding="utf-8"))
    plan = record["build_plan"]
    job = plan["job"]
    main_tex = record.get("main_tex") or plan.get("main_tex") or ""
    has_bib_sources = bool(record.get("bib_files")) or record.get("bib_backend", {}).get("backend") == "biber"
    source = repro.parent / "fixed"
    output = (args.out or repro.parent / "rebuilt.pdf").resolve()
    if source in output.parents:
        parser.error("choose an output outside fixed/ to keep the delivered sources intact")
    output.parent.mkdir(parents=True, exist_ok=True)
    with build_scratch(output.parent, "latex-rebuild-") as temporary:
        directory = Path(temporary) / "sources"
        stage_sources(source, directory, job, record["bib_backend"]["backend"], has_bib_sources=has_bib_sources)
        env = build_env(directory, main_tex)
        generated_pdf = directory / (job + ".pdf")
        log = directory / (job + ".log")
        for step in plan["steps"]:
            command = [step["tool"], *step["args"]]
            if step["tool"] not in ("bibtex", "biber"):
                generated_pdf.unlink(missing_ok=True)
                log.unlink(missing_ok=True)
            try:
                subprocess.run(command, cwd=directory, env=env, check=True)
            except (OSError, subprocess.CalledProcessError) as exc:
                parser.exit(1, f"Rebuild failed at {command!r}: {exc}\n")
        if not log.is_file() or not has_pdf(generated_pdf):
            parser.exit(1, "Rebuild finished without a fresh TeX log and PDF.\n")
        page_match = re.search(r"Output written on .+? \((\d+) pages?", log.read_text(encoding="utf-8", errors="replace"))
        facts = {"pages": int(page_match.group(1)) if page_match else None,
                 "pdf_sha256": hashlib.sha256(generated_pdf.read_bytes()).hexdigest()}
        shutil.copyfile(generated_pdf, output)
    if args.check_report:
        args.check_report.parent.mkdir(parents=True, exist_ok=True)
        args.check_report.write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
