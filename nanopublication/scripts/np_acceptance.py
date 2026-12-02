"""Exercise the shipped text-to-nanopublication example in a new directory."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new directory outside the Skill")
    args = parser.parse_args()
    skill = Path(__file__).resolve().parents[1]
    output = args.out.resolve()
    if output == skill or skill in output.parents:
        parser.error("--out must be outside the shared Skill directory")
    try:
        output.mkdir(parents=True)
    except OSError as exc:
        parser.error(str(exc))

    shutil.copytree(skill / "examples" / "text-case", output / "input")
    commands = [
        ["np_extract.py", "input/passage.txt", "--out", "text.txt", "--meta", "meta.json"],
        ["np_build.py", "preflight", "--assertions", "input/assertions.json", "--case", "input/case.json"],
        ["np_build.py", "finalise", "--assertions", "input/assertions.json", "--text", "text.txt",
         "--text-meta", "meta.json", "--case", "input/case.json", "--fields", "input/fields.json",
         "--out", "bundle", "--status", "success", "--log", "finalise.json"],
        ["np_validate.py", "bundle/result.json", "--text", "text.txt",
         "--case", "input/case.json", "--schema", str(skill / "schemas" / "nanopub.schema.json"),
         "--out", "validation.json"],
    ]
    records = []
    for index, (script, *arguments) in enumerate(commands, start=1):
        command = [sys.executable, "-B", "-X", "utf8", str(skill / "scripts" / script), *arguments]
        logfile = f"{index:02d}-{Path(script).stem}.log"
        with (output / logfile).open("wb") as stream:
            result = subprocess.run(command, cwd=output, stdout=stream, stderr=subprocess.STDOUT)
        records.append({"argv": command, "cwd": str(output), "exit_code": result.returncode, "log": logfile})
        (output / "commands.json").write_text(
            json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        if result.returncode:
            print(f"Sample command failed. See {output / logfile}", file=sys.stderr)
            return result.returncode
    print(f"Synthetic sample passed. See {output / 'bundle' / 'result.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
