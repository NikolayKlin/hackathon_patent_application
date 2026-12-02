"""Verify whole molecules against attachment-aware Markush rules."""

from collections import Counter, defaultdict
from functools import lru_cache

from rdkit import Chem

if __package__:
    from .markush_split import core_mappings
else:
    from markush_split import core_mappings


_HALOGENS = {9, 17, 35, 53}
_WIDENING = {"alkyl": 2, "alkoxy": 2, "haloalkyl": 2, "cycloalkyl": 1}


def _smiles(molecule) -> str:
    return Chem.MolToCXSmiles(
        Chem.RemoveHs(molecule), Chem.SmilesWriteParams(), Chem.CXSmilesFields.CX_ENHANCEDSTEREO
    )


def molecular_identity(molecule) -> str:
    """Canonical identity with isotope labels, charge and specified stereochemistry."""
    copy = Chem.Mol(molecule)
    for atom in copy.GetAtoms():
        atom.SetAtomMapNum(0)
    return _smiles(copy)


def _parts(molecule, compound, formula, mapping):
    """Keep the mapped core and cut only real bonds to distinct branches."""
    core = set(compound.core)
    copy = Chem.Mol(molecule)
    for atom in copy.GetAtoms():
        atom.SetAtomMapNum(0)
    cuts = []
    for bond in copy.GetBonds():
        first, second = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if (first in core) == (second in core):
            continue
        anchor, outside = (first, second) if first in core else (second, first)
        outside_atom = copy.GetAtomWithIdx(outside)
        if outside_atom.GetAtomicNum() == 1:
            continue
        if (compound.exocyclic.get(anchor) == outside_atom.GetSymbol()
                and outside_atom.GetDegree() == 1 and bond.GetBondType() == Chem.BondType.DOUBLE):
            continue
        cuts.append((bond, mapping[anchor]))
    if not cuts:
        return _smiles(copy), ()

    cut = Chem.FragmentOnBonds(
        copy, [bond.GetIdx() for bond, _ in cuts],
        dummyLabels=[(index, index) for index in range(1, len(cuts) + 1)],
        bondTypes=[bond.GetBondType() for bond, _ in cuts],
    )
    atom_maps = []
    fragments = Chem.GetMolFrags(cut, asMols=True, fragsMolAtomMapping=atom_maps)
    slots = {atom: number for number, atom in enumerate(formula.labels, start=1)}
    scaffold, branches = None, []
    for fragment, atoms in zip(fragments, atom_maps, strict=True):
        labels = [atom for atom in fragment.GetAtoms() if atom.GetAtomicNum() == 0]
        if core.intersection(atoms):
            if scaffold is not None:
                raise ValueError("после разбиения ядро распалось")
            scaffold = fragment
            continue
        if len(labels) != 1:
            raise ValueError("для ветви нужна одна точка присоединения")
        dummy = labels[0]
        temporary = dummy.GetIsotope()
        dummy.SetAtomMapNum(1)
        dummy.SetIsotope(0)
        branches.append((slots[cuts[temporary - 1][1]], _smiles(fragment), temporary, fragment, dummy))

    if scaffold is None or len(branches) != len(cuts):
        raise ValueError("ветви и связи с ядром разложились не полностью")
    seen = Counter()
    permanent = {}
    side = []
    for position, _, temporary, fragment, dummy in sorted(branches, key=lambda row: row[:3]):
        site = position + len(slots) * seen[position]
        seen[position] += 1
        permanent[temporary] = site
        dummy.SetAtomMapNum(site)
        side.append((site, _smiles(fragment)))
    for atom in scaffold.GetAtoms():
        if atom.GetAtomicNum() == 0:
            atom.SetAtomMapNum(permanent[atom.GetIsotope()])
            atom.SetIsotope(0)
    return _smiles(scaffold), tuple(sorted(side))


@lru_cache(maxsize=2048)
def _assembled_identity(scaffold: str, branches: tuple[str, ...]) -> str | None:
    combined = Chem.MolFromSmiles(scaffold)
    if combined is None:
        return None
    for branch in branches:
        molecule = Chem.MolFromSmiles(branch)
        if molecule is None:
            return None
        combined = Chem.CombineMols(combined, molecule)
    try:
        joined = Chem.molzip(combined) if branches else combined
        if joined is None or any(atom.GetAtomicNum() == 0 for atom in joined.GetAtoms()):
            return None
        Chem.SanitizeMol(joined)
        Chem.AssignStereochemistry(joined, cleanIt=True, force=True)
        return molecular_identity(joined)
    except (RuntimeError, ValueError):
        return None


@lru_cache(maxsize=4096)
def _family(smiles: str) -> tuple[str, int, tuple[int, ...]] | None:
    """Recognize simple neutral fragments whose size can be safely generalized."""
    fragment = Chem.MolFromSmiles(smiles)
    if fragment is None:
        return None
    dummies = [atom for atom in fragment.GetAtoms() if atom.GetAtomicNum() == 0]
    if len(dummies) != 1 or dummies[0].GetDegree() != 1:
        return None
    if any(atom.GetIsotope() or atom.GetFormalCharge() or atom.GetNumRadicalElectrons()
           or atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED for atom in fragment.GetAtoms()):
        return None
    if any(bond.GetBondType() != Chem.BondType.SINGLE for bond in fragment.GetBonds()):
        return None
    atoms = Counter(atom.GetAtomicNum() for atom in fragment.GetAtoms() if atom.GetAtomicNum())
    carbons = atoms[6]
    if not carbons:
        return None
    ring_info = fragment.GetRingInfo()
    if ring_info.NumRings():
        if set(atoms) == {6} and ring_info.NumRings() == 1 and len(ring_info.AtomRings()[0]) == carbons:
            return "cycloalkyl", carbons, ()
        return None
    if set(atoms) == {6}:
        return "alkyl", carbons, ()
    if atoms[8] == 1 and set(atoms) == {6, 8} and dummies[0].GetNeighbors()[0].GetAtomicNum() == 8:
        return "alkoxy", carbons, ()
    if set(atoms) <= {6} | _HALOGENS:
        types = tuple(sorted(atom for atom in atoms if atom in _HALOGENS for _ in range(atoms[atom])))
        return "haloalkyl", carbons, types
    return None


def _ranges(fragments: set[str]) -> dict:
    families = defaultdict(set)
    for fragment in fragments:
        family = _family(fragment)
        if family:
            kind, size, halogens = family
            families[kind, halogens].add(size)
    ranges = {"medium": [], "wide": []}
    for (kind, halogens), sizes in sorted(families.items()):
        maximum = max(sizes) + _WIDENING[kind]
        shared = {"kind": kind, "halogens": list(halogens)}
        ranges["medium"].append({**shared, "min_carbons": min(sizes), "max_carbons": maximum})
        ranges["wide"].append({
            **shared, "min_carbons": 3 if kind == "cycloalkyl" else 1,
            "max_carbons": max(maximum, 8 if kind == "cycloalkyl" else 6),
        })
    return ranges


def compile_structure_rules(formula, members, molecules) -> dict:
    """Record whole branches and their allowed joint assignments at each scaffold."""
    profiles = defaultdict(set)
    identities = set()
    failures = {}
    for compound in members:
        molecule = molecules[compound.number]
        identity = molecular_identity(molecule)
        reason = "Кольцевое ядро и места основных ветвей не совмещаются с формулой"
        for mapping in core_mappings(compound, formula.reference):
            try:
                scaffold, side = _parts(molecule, compound, formula, mapping)
            except (RuntimeError, ValueError) as error:
                reason = str(error)
                continue
            fragments = tuple(fragment for _, fragment in side)
            if _assembled_identity(scaffold, fragments) == identity:
                profiles[scaffold].add(side)
                identities.add(identity)
                break
            reason = "Собранная по правилам структура отличается от исходной молекулы"
        else:
            failures[compound.number] = reason

    scaffolds = []
    positions = list(formula.labels.values())
    for scaffold, assignments in sorted(profiles.items()):
        sites = defaultdict(set)
        for assignment in assignments:
            for site, fragment in assignment:
                sites[site].add(fragment)
        combinations = [list(fragment for _, fragment in assignment) for assignment in sorted(assignments)]
        scaffolds.append({
            "scaffold": scaffold,
            "sites": [{"map": site, "position": positions[(site - 1) % len(positions)],
                       "exact": sorted(fragments), "ranges": _ranges(fragments)}
                      for site, fragments in sorted(sites.items())],
            "combinations": combinations,
        })
    return {
        "scaffolds": scaffolds,
        "narrow_variant_count": len(identities),
        "build_failures": failures,
    }


def rules_at_breadth(rules: dict, breadth: str) -> dict:
    """Keep only the rules applied at the requested breadth."""
    if breadth not in {"narrow", "medium", "wide"}:
        raise ValueError("неизвестная широта формулы")
    scaffolds = []
    for profile in rules["scaffolds"]:
        sites = [{**site, "ranges": site["ranges"].get(breadth, [])} for site in profile["sites"]]
        scoped = {"scaffold": profile["scaffold"], "sites": sites}
        if breadth == "narrow":
            scoped["combinations"] = profile["combinations"]
        scaffolds.append(scoped)
    return {"assignment_rule": "observed_combinations" if breadth == "narrow" else "independent_at_each_site",
            "scaffolds": scaffolds}


def _allowed_fragment(site: dict, fragment: str) -> bool:
    if fragment in site["exact"]:
        return True
    family = _family(fragment)
    if not family:
        return False
    kind, size, halogens = family
    return any(rule["kind"] == kind and rule["halogens"] == list(halogens)
               and rule["min_carbons"] <= size <= rule["max_carbons"]
               for rule in site["ranges"])


def coverage_failure(molecule, compound, formula, rules: dict) -> str | None:
    """Return a failure reason or confirm an exact reconstruction from permitted pieces."""
    source_identity = molecular_identity(molecule)
    profiles = {profile["scaffold"]: profile for profile in rules["scaffolds"]}
    failure = "Кольцевое ядро и места основных ветвей не совмещаются с формулой"
    matched_scaffold = False
    for mapping in core_mappings(compound, formula.reference):
        try:
            scaffold, side = _parts(molecule, compound, formula, mapping)
        except (RuntimeError, ValueError):
            failure = "Не удалось разложить молекулу на ядро и ветви с однозначным присоединением"
            continue
        profile = profiles.get(scaffold)
        if not profile:
            if not matched_scaffold:
                failure = "В правилах отсутствует этот вариант ядра или связей с ветвями"
            continue
        matched_scaffold = True
        fragments = tuple(fragment for _, fragment in side)
        if [site for site, _ in side] != [site["map"] for site in profile["sites"]]:
            failure = "Число или места присоединения ветвей расходятся с правилами"
            continue
        if "combinations" in profile:
            allowed = any(tuple(combination) == fragments for combination in profile["combinations"])
        else:
            allowed = all(_allowed_fragment(site, fragment)
                          for site, fragment in zip(profile["sites"], fragments, strict=True))
        if not allowed:
            failure = "В правилах отсутствует эта ветвь или сочетание ветвей"
            continue
        if _assembled_identity(profile["scaffold"], fragments) == source_identity:
            return None
        failure = "Собранная по правилам структура отличается от исходной молекулы"
    return failure
