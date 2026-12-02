"""Align one common Markush core from molecular graphs."""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field

import networkx as nx


_HALOGENS = {"F", "Cl", "Br", "I"}


@dataclass(frozen=True)
class Substituent:
    kind: str
    carbons: int
    distance: int
    signature: str


@dataclass(frozen=True)
class Ring:
    signature: str
    name: str
    substituents: tuple[Substituent, ...]
    aromatic_size: int | None = field(default=None, compare=False)
    aromatic: bool = field(default=False, compare=False)

    def narrow_label(self) -> str:
        decorations = ", ".join(
            f"{part.kind} C{part.carbons}-{part.distance}" for part in self.substituents
        )
        return f"{self.name} ({decorations})" if decorations else self.name


@dataclass(frozen=True)
class Branch:
    anchor: int
    role: str
    rings: tuple[Ring, ...]
    methylene: bool = False


@dataclass(frozen=True)
class Compound:
    number: int
    core: nx.Graph
    exocyclic: dict[int, str]
    branches: tuple[Branch, ...]


AtomState = tuple[str, str | None]
Module = tuple[int, str, int]


@dataclass(frozen=True)
class Formula:
    reference: Compound
    labels: dict[int, str]
    states: dict[int, set[AtomState]]
    orders: dict[tuple[int, int], set[int]]
    rings: dict[Module, set[Ring]]
    substituent_positions: set[int]
    methylene_linker: bool


def _graph(molecule) -> nx.Graph:
    graph = nx.Graph()
    for atom in molecule.GetAtoms():
        if atom.GetAtomicNum() != 1:
            graph.add_node(atom.GetIdx(), element=atom.GetSymbol(), hydrogens=atom.GetTotalNumHs(True))
    for bond in molecule.GetBonds():
        first, second = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if first in graph and second in graph:
            order = 4 if bond.GetIsAromatic() else int(bond.GetBondTypeAsDouble())
            graph.add_edge(first, second, order=order)
    return graph


def _ring_systems(graph: nx.Graph) -> list[set[int]]:
    systems = [set(cycle) for cycle in nx.minimum_cycle_basis(graph)]
    while True:
        pair = next(
            ((i, j) for i in range(len(systems)) for j in range(i + 1, len(systems))
             if len(systems[i] & systems[j]) >= 2),
            None,
        )
        if pair is None:
            return systems
        i, j = pair
        systems[i] |= systems.pop(j)


def _signature(graph: nx.Graph, marked: set[int]) -> str:
    fragment = graph.copy()
    for atom, node in fragment.nodes(data=True):
        node["label"] = node["element"] + ("*" if atom in marked else "")
    return nx.weisfeiler_lehman_graph_hash(fragment, node_attr="label", edge_attr="order", iterations=4)


def _substituent(graph: nx.Graph, atoms: set[int], root: int, anchor: int, distance: int) -> Substituent:
    elements = [graph.nodes[atom]["element"] for atom in atoms]
    types = set(elements)
    carbons = elements.count("C")
    if types == {"C"}:
        kind = "alkyl"
    elif carbons and types <= {"C"} | _HALOGENS and types & _HALOGENS:
        kind = "haloalkyl"
    elif carbons and graph.nodes[root]["element"] == "O" and types <= {"C", "O"}:
        kind = "alkoxy"
    else:
        kind = "other"
    return Substituent(kind, carbons, distance, _signature(graph.subgraph(atoms | {anchor}), {anchor}))


def _ring_name(ring: nx.Graph, entry: int, exits: set[int], signature: str, saturated: bool) -> str:
    nitrogens = [atom for atom, node in ring.nodes(data=True) if node["element"] == "N"]
    carbon_and_nitrogen = all(node["element"] in {"C", "N"} for _, node in ring.nodes(data=True))
    size = len(ring)
    if saturated and size == 8 and carbon_and_nitrogen and not nitrogens:
        if nx.is_isomorphic(ring, nx.cubical_graph()):
            return "1,4-cubanediyl" if len(exits) == 1 and nx.shortest_path_length(ring, entry, next(iter(exits))) == 3 else "cubane"
    if carbon_and_nitrogen and all(order == 4 for _, _, order in ring.edges(data="order")):
        if size == 6 and not nitrogens:
            return "1,4-phenylene" if len(exits) == 1 and nx.shortest_path_length(ring, entry, next(iter(exits))) == 3 else "benzene"
        if size == 6 and len(nitrogens) == 1:
            return "pyridinediyl" if exits else "pyridine"
        if size == 6 and len(nitrogens) == 2:
            distance = nx.shortest_path_length(ring, *nitrogens)
            if distance == 2 and all(nx.shortest_path_length(ring, entry, atom) == 2 for atom in nitrogens):
                return "pyrimidin-5-yl"
            return ("pyridazine", "pyrimidine", "pyrazine")[distance - 1]
        if size == 5 and len(nitrogens) == 2:
            return "pyrazole" if ring.has_edge(*nitrogens) else "imidazole"
    return f"ring[{signature[:6]}]"


def _ring_modules(branch: nx.Graph, root: int) -> tuple[Ring, ...]:
    systems = _ring_systems(branch)
    all_ring_atoms = set().union(*systems)
    distances = nx.single_source_shortest_path_length(branch, root)
    systems.sort(key=lambda atoms: (min(distances[atom] for atom in atoms), -len(atoms), min(atoms)))
    rings = []
    for atoms in systems:
        entry = min(atoms, key=lambda atom: (distances[atom], atom))
        ring = branch.subgraph(atoms)
        outside = nx.restricted_view(branch, atoms, [])
        exits = set()
        decorations = []
        for atom in sorted(atoms):
            for neighbour in branch[atom]:
                if neighbour in atoms:
                    continue
                component = nx.node_connected_component(outside, neighbour)
                if component & all_ring_atoms:
                    if distances[neighbour] > distances[atom]:
                        exits.add(atom)
                elif atom != entry or distances[neighbour] >= distances[entry]:
                    distance = nx.shortest_path_length(ring, entry, atom)
                    decorations.append(_substituent(branch, component, neighbour, atom, distance))
        signature = _signature(ring, {entry} | exits)
        orders = {order for _, _, order in ring.edges(data="order")}
        saturated = orders == {1}
        single_ring = len(nx.minimum_cycle_basis(ring)) == 1
        cycloalkyl = saturated and single_ring and all(
            node["element"] == "C" for _, node in ring.nodes(data=True)
        )
        name = f"cycloalkyl C{len(atoms)}" if cycloalkyl else _ring_name(ring, entry, exits, signature, saturated)
        decorations.sort(key=lambda part: (part.distance, part.kind, part.carbons, part.signature))
        rings.append(Ring(
            signature, name, tuple(decorations),
            aromatic_size=len(atoms) if single_ring and orders == {4} else None,
            aromatic=orders == {4},
        ))
    return tuple(rings)


def decompose(number: int, molecule) -> Compound:
    graph = _graph(molecule)
    if not graph or not nx.is_connected(graph):
        raise ValueError("структура должна состоять из одного связного фрагмента")
    systems = _ring_systems(graph)
    if not systems:
        raise ValueError("кольцевой каркас не найден")
    core_atoms = max(systems, key=lambda atoms: (
        len(atoms), sum(graph.nodes[atom]["element"] != "C" for atom in atoms), -min(atoms)
    ))
    ring_atoms = set().union(*systems)
    outside = nx.restricted_view(graph, core_atoms, [])
    exocyclic = {}
    branches = []
    for atom in sorted(core_atoms):
        for neighbour in graph[atom]:
            if neighbour in core_atoms:
                continue
            element = graph.nodes[neighbour]["element"]
            if graph.degree(neighbour) == 1 and element in {"O", "S"} and graph[atom][neighbour]["order"] == 2:
                exocyclic[atom] = element
                continue
            part = nx.node_connected_component(outside, neighbour)
            attachments = sum(1 for member in part for adjacent in graph[member] if adjacent in core_atoms)
            if attachments != 1:
                raise ValueError("заместитель соединён с ядром в нескольких точках")
            if not part & ring_atoms:
                branches.append(Branch(atom, "small", ()))
                continue
            role = "aryl" if neighbour in ring_atoms else "linker"
            methylene = (role == "linker" and element == "C" and graph.nodes[neighbour]["hydrogens"] == 2
                         and graph.degree(neighbour) == 2
                         and any(adjacent in ring_atoms for adjacent in graph[neighbour] if adjacent != atom))
            branches.append(Branch(atom, role, _ring_modules(graph.subgraph(part), neighbour), methylene=methylene))
    core = graph.subgraph(core_atoms).copy()
    for atom in core:
        core.nodes[atom]["roles"] = tuple(sorted(
            branch.role for branch in branches if branch.anchor == atom and branch.role != "small"
        ))
    return Compound(number, core, exocyclic, tuple(branches))


def core_mappings(compound: Compound, reference: Compound) -> Iterator[dict[int, int]]:
    matcher = nx.isomorphism.GraphMatcher(
        compound.core, reference.core, node_match=lambda a, b: a["roles"] == b["roles"]
    )
    return matcher.isomorphisms_iter()


def _scaffold_labels(core: nx.Graph) -> dict[int, str]:
    """Read the position numbering in the diagram from the fused 5/6-ring topology."""
    cycles = sorted(nx.minimum_cycle_basis(core), key=len)
    if [len(cycle) for cycle in cycles] == [5, 6]:
        five, six = map(set, cycles)
        fusion = five & six
        aryl = [atom for atom in six - fusion if "aryl" in core.nodes[atom]["roles"]]
        linker = [atom for atom in five - fusion if "linker" in core.nodes[atom]["roles"]]
        if len(fusion) == 2 and len(aryl) == len(linker) == 1:
            c1, x5 = aryl[0], linker[0]
            below = set(core[x5]) & fusion
            if len(below) == 1:
                x4 = next(iter(below))
                c4 = next(iter(fusion - below))
                across_five = nx.shortest_path(core.subgraph(five - {x4}), x5, c4)
                across_six = nx.shortest_path(core.subgraph(six - {x4}), c4, c1)
                x3 = (set(core[c1]) & set(core[x4])) - fusion
                if len(across_five) == len(across_six) == 4 and len(x3) == 1:
                    _, x6, x7, _ = across_five
                    _, x1, x2, _ = across_six
                    return {c1: "C1", c4: "C4", x1: "X1", x2: "X2", next(iter(x3)): "X3",
                            x4: "X4", x5: "X5", x6: "X6", x7: "X7"}
    return {atom: f"X{ordinal}" for ordinal, atom in enumerate(sorted(core), start=1)}


def compile_formula(members: list[Compound]) -> Formula:
    reference = members[0]
    labels = _scaffold_labels(reference.core)
    states, orders, rings = (defaultdict(set) for _ in range(3))
    substituent_positions = set()
    linkers = []
    for compound in members:
        mapping = next(core_mappings(compound, reference), None)
        if mapping is None:
            continue
        for atom, node in compound.core.nodes(data=True):
            states[mapping[atom]].add((node["element"], compound.exocyclic.get(atom)))
        for first, second, order in compound.core.edges(data="order"):
            orders[tuple(sorted((mapping[first], mapping[second])))].add(order)
        for branch in compound.branches:
            anchor = mapping[branch.anchor]
            if branch.role == "small":
                substituent_positions.add(anchor)
            if branch.role == "linker":
                linkers.append(branch.methylene)
            for slot, ring in enumerate(branch.rings, start=1):
                rings[anchor, branch.role, slot].add(ring)
    return Formula(
        reference, labels, dict(states), dict(orders), dict(rings), substituent_positions,
        bool(linkers) and all(linkers),
    )
