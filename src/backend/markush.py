"""Build a single Markush formula and export it at the selected breadth."""

import argparse
import base64
import json
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory, gettempdir
from zipfile import BadZipFile, ZipFile

if __package__:
    from .markush_draw import draw_formula
    from .markush_preview import render_preview
    from .markush_split import Formula, compile_formula, decompose
    from .markush_verify import (
        compile_structure_rules, coverage_failure, molecular_identity, rules_at_breadth,
    )
    from .parsers import _read_property, iter_sdf_molecules
else:
    from markush_draw import draw_formula
    from markush_preview import render_preview
    from markush_split import Formula, compile_formula, decompose
    from markush_verify import compile_structure_rules, coverage_failure, molecular_identity, rules_at_breadth
    from parsers import _read_property, iter_sdf_molecules


BREADTHS = {
    "narrow": ("Узкая", "Точные сочетания заместителей, встречающиеся в исходных молекулах."),
    "medium": ("Средняя", "Новые сочетания известных ветвей и расширенные диапазоны размеров простых заместителей."),
    "wide": ("Широкая", "Более широкие диапазоны простых заместителей. Варианты ядра и сложные ветви заданы исходными структурами."),
}
_DATASET_NAMES = {"01_cdk4_cdk6": "CDK4/CDK6", "02_kras_g12c": "KRAS G12C"}


def _schematic(formula: Formula) -> dict:
    labels = formula.labels
    return {
        "diagram_png_base64": base64.b64encode(draw_formula(formula)).decode("ascii"),
        "core": {
            "positions": [
                {"id": name, "observed": [
                    {"element": element, "exocyclic_double_bond": exocyclic}
                    for element, exocyclic in sorted(formula.states[atom], key=str)
                ]}
                for atom, name in labels.items()
            ],
            "bonds": [
                {"from": labels[first], "to": labels[second], "observed_orders": sorted(orders)}
                for (first, second), orders in sorted(formula.orders.items())
            ],
            "bond_order_encoding": {"1": "single", "2": "double", "3": "triple", "4": "aromatic"},
        },
        "observed_ring_modules": [
            {"position": labels[anchor], "role": role, "module": slot,
             "observed": sorted({ring.narrow_label() for ring in rings})}
            for (anchor, role, slot), rings in sorted(formula.rings.items())
        ],
    }


def build_options(sdf_path: str | Path) -> dict:
    """Build one diagram and validate its three definitions against every SDF record."""
    path = Path(sdf_path)
    molecules = dict(iter_sdf_molecules(path))
    members, decomposition_issues = {}, {}
    samples = []
    for number, molecule in molecules.items():
        samples.append({"record_index": number,
                        "code": _read_property(molecule, "Compound_No") or _read_property(molecule, "_Name")})
        try:
            members[number] = decompose(number, molecule)
        except ValueError as error:
            decomposition_issues[number] = str(error)

    formula = compile_formula(list(members.values())) if members else None
    common = compile_structure_rules(formula, members.values(), molecules) if formula else {
        "scaffolds": [], "narrow_variant_count": 0, "build_failures": {},
    }
    build_failures = {**decomposition_issues, **common["build_failures"]}
    options = {}
    for breadth, (label, description) in BREADTHS.items():
        rules = rules_at_breadth(common, breadth)
        covered, missing = [], []
        for number, molecule in molecules.items():
            reason = build_failures.get(number)
            if reason is None:
                reason = coverage_failure(molecule, members[number], formula, rules)
            if reason is None:
                covered.append(number)
            else:
                missing.append({"record_index": number, "reason": reason})
        options[breadth] = {
            "label": label,
            "description": description,
            "variant_count": common["narrow_variant_count"] if breadth == "narrow" else None,
            "coverage": {"covered": covered, "missing": missing},
            "rules": rules,
        }

    return {
        "schema_version": 4,
        "source": {
            "file": path.name,
            "record_count": len(molecules),
            "unique_structures": len({molecular_identity(molecule) for molecule in molecules.values()}),
            "records": samples,
        },
        "formula": _schematic(formula) if common["scaffolds"] else None,
        "breadths": options,
    }


def select_markush(options: dict, breadth: str) -> dict:
    """Return the selected definition and its diagram if it covers the full set."""
    if breadth not in BREADTHS:
        raise ValueError(f"неизвестная широта формулы: {breadth}")
    selected = options["breadths"][breadth]
    coverage = selected["coverage"]
    if coverage["missing"]:
        records = ", ".join(str(issue["record_index"]) for issue in coverage["missing"])
        raise ValueError(f"формула не покрывает записи SDF: {records}")
    if options["formula"] is None or not coverage["covered"]:
        raise ValueError("нет общей формулы для экспорта")
    return {
        "schema_version": options["schema_version"],
        "source": options["source"],
        "breadth": {"id": breadth, "label": selected["label"], "description": selected["description"],
                    "variant_count": selected["variant_count"]},
        "coverage": coverage,
        "formula": {**options["formula"], "rules": selected["rules"]},
    }


def build_archive_options(archive_path: Path) -> list[dict]:
    """Run each <dataset>/input/structures.sdf in a test bundle."""
    datasets = []
    seen = set()
    temp_root = Path(gettempdir()).resolve()
    with ZipFile(archive_path) as archive, TemporaryDirectory(prefix="markush-input-", dir=temp_root) as directory:
        target = Path(directory).resolve() / "structures.sdf"
        if target.parent.parent != temp_root:
            raise RuntimeError("временная папка оказалась вне каталога временных файлов")
        for source in sorted(archive.namelist()):
            parts = PurePosixPath(source).parts
            if len(parts) != 3 or parts[1:] != ("input", "structures.sdf"):
                continue
            name = parts[0]
            if name in seen:
                raise ValueError(f"в архиве несколько SDF для набора {name}")
            seen.add(name)
            target.write_bytes(archive.read(source))
            datasets.append({
                "id": name if name in _DATASET_NAMES else f"dataset_{len(datasets) + 1:02d}",
                "name": _DATASET_NAMES.get(name, name),
                "options": build_options(target),
            })
    if not datasets:
        raise ValueError("в ZIP нужны файлы вида папка_набора/input/structures.sdf")
    return datasets


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    cli = argparse.ArgumentParser(description="Одна формула Маркуша на набор структур из SDF")
    cli.add_argument("--sdf", type=Path, help="Исходный SDF")
    cli.add_argument("--name", help="Название набора из --sdf для просмотра")
    cli.add_argument("--archive", type=Path, help="ZIP с тестовыми наборами патентов")
    cli.add_argument("--out-dir", type=Path, required=True, help="Папка для HTML, PNG и JSON")
    cli.add_argument("--breadth", choices=tuple(BREADTHS), help="Широта для экспорта JSON")
    args = cli.parse_args()
    if not (args.sdf or args.archive):
        cli.error("укажите --sdf или --archive")
    if args.name and not args.sdf:
        cli.error("--name используется вместе с --sdf")

    try:
        datasets = []
        if args.sdf:
            datasets.append({"id": "sdf", "name": args.name or args.sdf.stem, "options": build_options(args.sdf)})
        if args.archive:
            datasets.extend(build_archive_options(args.archive))

        export_errors = []
        for dataset in datasets:
            options = dataset["options"]
            directory = args.out_dir / dataset["id"]
            directory.mkdir(parents=True, exist_ok=True)
            _write_json(directory / "markush_options.json", options)
            image = directory / "formula.png"
            if options["formula"]:
                image.write_bytes(base64.b64decode(options["formula"]["diagram_png_base64"]))
            else:
                image.unlink(missing_ok=True)
            if args.breadth:
                path = directory / f"markush_selected_{args.breadth}.json"
                try:
                    selection = select_markush(options, args.breadth)
                except ValueError as error:
                    path.unlink(missing_ok=True)
                    export_errors.append(f'{dataset["name"]}: {error}')
                else:
                    _write_json(path, selection)
            count = options["source"]["record_count"]
            coverage = ", ".join(f'{entry["label"]} {len(entry["coverage"]["covered"])}/{count}'
                                 for entry in options["breadths"].values())
            print(f'{dataset["name"]}: {coverage}')

        report = args.out_dir / "markush_preview.html"
        report.write_text(render_preview(datasets, args.breadth or "narrow"), encoding="utf-8")
        print(f"HTML: {report}")
        if export_errors:
            cli.exit(1, "\n".join(export_errors) + "\n")
    except (OSError, BadZipFile, RuntimeError, ValueError) as error:
        cli.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
