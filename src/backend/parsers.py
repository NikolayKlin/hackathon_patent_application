"""Read small-molecule SDF files and draw the structures as PNGs."""

import argparse
import json
import math
from collections.abc import Iterator
from pathlib import Path
from tempfile import NamedTemporaryFile

from rdkit import Chem
from rdkit.Chem import Draw, inchi, rdDepictor, rdMolDescriptors


DEFAULT_PNG_DIR = Path("data") / "structures_png"
_SUBSCRIPT_DIGITS = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")

# The first atom of each fragment attaches to the rest of the molecule.
_SUP_FRAGMENTS = {
    "CF3": "C(F)(F)F",
    "OCF3": "OC(F)(F)F",
    "CH3": "C",
    "Me": "C",
    "Et": "CC",
    "OMe": "OC",
    "OEt": "OCC",
    "iPr": "C(C)C",
    "tBu": "C(C)(C)C",
    "Ph": "c1ccccc1",
}

type SdfRecord = dict[str, str | int | float | None]


def _read_property(source: Chem.Mol | Chem.SubstanceGroup, name: str) -> str | None:
    if source.HasProp(name):
        return source.GetProp(name).strip() or None
    return None


def _read_ic50(mol: Chem.Mol, name: str) -> float | None:
    value = _read_property(mol, name)
    if value is None:
        return None

    try:
        result = float(value)
    except ValueError as error:
        raise ValueError(f"поле {name} должно содержать число, получено {value!r}") from error
    if not math.isfinite(result):
        raise ValueError(f"поле {name} должно содержать конечное число")
    return result


def _check_cf3(mol: Chem.Mol, indices: set[int]) -> None:
    atoms = sorted((mol.GetAtomWithIdx(index).GetAtomicNum(), index) for index in indices)
    if [element for element, _ in atoms] != [6, 9, 9, 9]:
        raise ValueError("группа CF3 должна содержать один углерод и три атома фтора")

    carbon = atoms[0][1]
    bonds = [mol.GetBondBetweenAtoms(carbon, fluorine) for _, fluorine in atoms[1:]]
    if any(bond is None or bond.GetBondType() != Chem.BondType.SINGLE for bond in bonds):
        raise ValueError("в группе CF3 должны быть три одинарные связи C–F")


def _expand_sup_groups(mol: Chem.Mol) -> Chem.Mol:
    dummy_indices = {atom.GetIdx() for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0}
    replacements: dict[int, str] = {}

    for group in Chem.GetMolSubstanceGroups(mol):
        if group.GetProp("TYPE") != "SUP":
            continue

        label = (_read_property(group, "LABEL") or "").translate(_SUBSCRIPT_DIGITS)
        members = set(group.GetAtoms())
        if not members:
            raise ValueError(f"SUP-группа {label!r} без атомов")

        placeholders = members & dummy_indices
        if not placeholders:
            if label == "CF3":
                _check_cf3(mol, members)
            continue

        fragment = _SUP_FRAGMENTS.get(label)
        if fragment is None:
            raise ValueError(f"неизвестное сокращение SUP {label!r}")
        if len(members) != 1:
            raise ValueError(f"неоднозначный состав нераскрытой SUP-группы {label!r}")

        index = next(iter(placeholders))
        bonds = mol.GetAtomWithIdx(index).GetBonds()
        if len(bonds) != 1 or bonds[0].GetBondType() != Chem.BondType.SINGLE:
            raise ValueError(f"сокращению {label!r} нужна одна одинарная связь с молекулой")
        if index in replacements:
            raise ValueError(f"у одного псевдоатома несколько сокращений SUP, включая {label!r}")
        replacements[index] = fragment

    if dummy_indices.difference(replacements):
        raise ValueError("в структуре есть псевдоатом без распознанного сокращения SUP")
    if not replacements:
        return mol

    expanded = Chem.RWMol(mol)
    for index, smiles in replacements.items():
        fragment = Chem.MolFromSmiles(smiles)
        # Replacing the atom in place preserves its bond to the rest of the molecule.
        expanded.ReplaceAtom(index, fragment.GetAtomWithIdx(0))
        indices = {0: index}
        for atom in list(fragment.GetAtoms())[1:]:
            indices[atom.GetIdx()] = expanded.AddAtom(atom)
        for bond in fragment.GetBonds():
            expanded.AddBond(
                indices[bond.GetBeginAtomIdx()],
                indices[bond.GetEndAtomIdx()],
                bond.GetBondType(),
            )

    Chem.SanitizeMol(expanded)
    Chem.AssignStereochemistry(expanded, cleanIt=True, force=True)
    return expanded


def _write_structure_png(mol: Chem.Mol, path: Path) -> None:
    drawing = Chem.Mol(mol)
    Chem.ClearMolSubstanceGroups(drawing)
    rdDepictor.Compute2DCoords(drawing)
    image = Draw.MolToImage(drawing, size=(700, 420))

    temp_path = None
    try:
        with NamedTemporaryFile(dir=path.parent, suffix=".png", delete=False) as output:
            temp_path = Path(output.name)
            image.save(output, format="PNG")
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def iter_sdf_molecules(sdf_path: str | Path) -> Iterator[tuple[int, Chem.Mol]]:
    """Read numbered records with their SUP groups expanded, without rendering images."""
    path = Path(sdf_path)
    source = path.read_text(encoding="utf-8-sig")
    if not source.strip():
        raise ValueError(f"{path.name}: файл SDF пуст")

    supplier = Chem.SDMolSupplier()
    supplier.SetData(source, removeHs=False)
    if not len(supplier):
        raise ValueError(f"{path.name}: файл SDF не содержит записей")

    for index, mol in enumerate(supplier, start=1):
        location = f"{path.name}, запись {index}"
        if mol is None:
            raise ValueError(f"{location}: RDKit не прочитал структуру")

        try:
            structure = _expand_sup_groups(mol)
        except (RuntimeError, ValueError) as error:
            raise ValueError(f"{location}: {error}") from error
        yield index, structure


def parse_sdf(
    sdf_path: str | Path, png_dir: str | Path = DEFAULT_PNG_DIR
) -> list[SdfRecord]:
    """Return one record per molecule and write its PNG in a per-source folder."""
    path = Path(sdf_path)
    output_dir = Path(png_dir) / path.stem
    records: list[SdfRecord] = []
    drawings: list[tuple[Chem.Mol, Path]] = []
    for index, structure in iter_sdf_molecules(path):
        location = f"{path.name}, запись {index}"
        try:
            key = inchi.MolToInchiKey(structure)
            if not key:
                raise ValueError("не удалось вычислить InChIKey")

            compound_no = _read_property(structure, "Compound_No")
            png_path = output_dir / f"record_{index:03d}.png"
            records.append({
                "record_index": index,
                "compound_no": int(compound_no) if compound_no is not None else None,
                "smiles": Chem.MolToSmiles(structure, canonical=True, isomericSmiles=True),
                "inchikey": key,
                "formula": rdMolDescriptors.CalcMolFormula(structure),
                "usp1_ic50_nm": _read_ic50(structure, "USP1_IC50_nM"),
                "mda_ic50_nm": _read_ic50(structure, "MDA_MB_436_IC50_nM"),
                "usp1_category_sdf": _read_property(structure, "USP1_IC50_Category"),
                "mda_category_sdf": _read_property(structure, "MDA_MB_436_IC50_Category"),
                "png_path": str(png_path),
            })
            drawings.append((structure, png_path))
        except (RuntimeError, ValueError) as error:
            raise ValueError(f"{location}: {error}") from error

    output_dir.mkdir(parents=True, exist_ok=True)
    for structure, png_path in drawings:
        _write_structure_png(structure, png_path)
    return records


def main() -> None:
    cli = argparse.ArgumentParser(description="Разобрать SDF и сохранить структуры в PNG")
    cli.add_argument("sdf", type=Path, help="Путь к файлу SDF")
    cli.add_argument("--png-dir", type=Path, default=DEFAULT_PNG_DIR, help="Папка для PNG")
    args = cli.parse_args()
    try:
        records = parse_sdf(args.sdf, args.png_dir)
    except (OSError, RuntimeError, ValueError) as error:
        cli.exit(1, f"{error}\n")
    print(json.dumps(records, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
