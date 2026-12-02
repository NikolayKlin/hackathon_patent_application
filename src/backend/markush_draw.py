"""Draw a Markush scaffold using the layout and labels of the reference diagrams."""

from math import cos, dist, radians, sin

import networkx as nx
from rdkit import Chem
from rdkit.Chem import rdDepictor
from rdkit.Chem.Draw import rdMolDraw2D
from rdkit.Geometry import Point2D

if __package__:
    from .markush_split import Formula
else:
    from markush_split import Formula


_INK = (0.08, 0.09, 0.11)
_POSITION = (0.67, 0.22, 0.08)
_SUBSTITUENT = (0.17, 0.36, 0.64)
_NITROGEN = (0.12, 0.20, 0.66)
_DASH = (0.49, 0.52, 0.56)
_SCALE = 2
_CORE = {
    "C1": (240, 139), "X2": (240, 72), "X1": (298, 38), "C4": (356, 72),
    "X4": (356, 139), "X3": (298, 173), "X5": (420, 160), "X6": (458, 105),
    "X7": (420, 52),
}
_RING_A = ((120, 139), (180, 174), (180, 242), (120, 277), (60, 242), (60, 174))
_RING_B = ((548, 190), (619, 204), (641, 265), (597, 311), (529, 296), (507, 237))
_CUBANE_FRONT = ((517, 233), (580, 226), (594, 285), (531, 292))
_CUBANE_BACK = ((554, 196), (617, 189), (631, 248), (568, 255))


def _point(coordinate):
    return Point2D(coordinate[0] * _SCALE, coordinate[1] * _SCALE)


def _toward(start, end, fraction):
    return tuple(first + (second - first) * fraction for first, second in zip(start, end, strict=True))


class _Canvas:
    def __init__(self):
        self.drawer = rdMolDraw2D.MolDraw2DCairo(730 * _SCALE, 335 * _SCALE)
        self.drawer.ClearDrawing()

    def bond(self, start, end, start_gap=0, end_gap=0, *, colour=_INK, width=2.2):
        length = dist(start, end)
        first = _toward(start, end, start_gap / length)
        second = _toward(end, start, end_gap / length)
        self.drawer.SetColour(colour)
        self.drawer.SetLineWidth(width * _SCALE)
        self.drawer.DrawLine(_point(first), _point(second), True)

    def label(self, text, at, colour=_INK, size=17):
        self.drawer.SetColour(colour)
        self.drawer.SetFontSize(size * _SCALE)
        self.drawer.DrawString(text, _point(at), 0, True)

    def dashed_bond(self, start, end):
        for section in range(6):
            self.bond(_toward(start, end, section / 6), _toward(start, end, (section + 0.6) / 6),
                      colour=_DASH, width=1.35)

    def dashed_circle(self, centre, radius):
        def point(angle):
            angle = radians(angle)
            return (centre[0] + radius * cos(angle), centre[1] + radius * sin(angle))

        for angle in range(0, 360, 12):
            self.bond(point(angle), point(angle + 7), colour=_DASH, width=1.15)

    def png(self):
        self.drawer.FinishDrawing()
        return self.drawer.GetDrawingText()


def _fits_reference(formula: Formula) -> bool:
    if set(formula.labels.values()) != set(_CORE) or not formula.methylene_linker:
        return False
    c1 = next(atom for atom, label in formula.labels.items() if label == "C1")
    modules = formula.rings.get((c1, "aryl", 1), ())
    return bool(modules) and all(
        ring.name == "pyrimidin-5-yl"
        and [(part.kind, part.distance) for part in ring.substituents] == [("alkoxy", 1)]
        for ring in modules
    ) and (c1, "aryl", 2) in formula.rings


def _draw_ring_b(canvas: _Canvas, formula: Formula):
    anchor = next(atom for atom, label in formula.labels.items() if label == "X5")
    rings = formula.rings[(anchor, "linker", 1)]
    if {ring.name for ring in rings} == {"1,4-cubanediyl"}:
        for face in (_CUBANE_FRONT, _CUBANE_BACK):
            for index, first in enumerate(face):
                canvas.bond(first, face[(index + 1) % len(face)])
        for first, second in zip(_CUBANE_FRONT, _CUBANE_BACK, strict=True):
            canvas.bond(first, second)
        canvas.label("B", (582, 309), _SUBSTITUENT, 18)
        return _CUBANE_FRONT[0], _CUBANE_BACK[2]
    aromatic = all(ring.aromatic for ring in rings)
    draw_edge = canvas.bond if aromatic else canvas.dashed_bond
    for index, first in enumerate(_RING_B):
        draw_edge(first, _RING_B[(index + 1) % len(_RING_B)])
    if aromatic:
        canvas.dashed_circle((574, 251), 34)
    canvas.label("B", (574, 251), _SUBSTITUENT, 20)
    return _RING_B[5], _RING_B[2]


def _reference_diagram(formula: Formula) -> bytes:
    canvas = _Canvas()
    labels = {}
    for atom, name in formula.labels.items():
        states = formula.states[atom]
        if len(states) == 1 and next(iter(states))[1] is None:
            element = next(iter(states))[0]
            if name.startswith("X") or element != "C":
                labels[name] = element
        else:
            labels[name] = f"X<sup>{name[1:]}</sup>" if name.startswith("X") else name

    gaps = {name: 17 if "<sup>" in text else 13 for name, text in labels.items()}
    for first, second in formula.orders:
        left, right = formula.labels[first], formula.labels[second]
        canvas.bond(_CORE[left], _CORE[right], gaps.get(left, 0), gaps.get(right, 0))
    canvas.dashed_circle((298, 105), 34)
    canvas.dashed_circle((402, 105), 28)
    for name, text in labels.items():
        canvas.label(text, _CORE[name], _POSITION, 18)

    nitrogens = {3, 5}
    for index, first in enumerate(_RING_A):
        following = (index + 1) % len(_RING_A)
        canvas.bond(first, _RING_A[following], 11 if index in nitrogens else 0, 11 if following in nitrogens else 0)
    for first, second in ((0, 1), (2, 3), (4, 5)):
        centre = (120, 208)
        start = _toward(_RING_A[first], centre, 0.14)
        end = _toward(_RING_A[second], centre, 0.14)
        canvas.bond(start, end, 9, 9, width=1.7)
    canvas.bond(_RING_A[1], _CORE["C1"], end_gap=gaps.get("C1", 0))
    for index in sorted(nitrogens):
        canvas.label("N", _RING_A[index], _NITROGEN)
    canvas.label("A", (120, 208), _SUBSTITUENT, 20)
    canvas.bond(_RING_A[0], (120, 76), end_gap=15)
    canvas.label("R<sup>A2</sup>", (120, 76), _SUBSTITUENT)
    canvas.bond(_RING_A[2], (236, 273), end_gap=17)
    canvas.label("R<sup>A1</sup>", (236, 273), _SUBSTITUENT)

    entry, exit_atom = _draw_ring_b(canvas, formula)
    canvas.bond(_CORE["X5"], (444, 220), start_gap=gaps.get("X5", 0), end_gap=16)
    canvas.bond((444, 220), entry, start_gap=22)
    canvas.label("CH<sub>2</sub>", (444, 220))
    canvas.bond(exit_atom, (697, 278), end_gap=18)
    canvas.label("R<sup>B1</sup>", (697, 278), _SUBSTITUENT)
    return canvas.png()


def _layout_coordinates(molecule):
    """Use RDKit to arrange the schematic graph, then fit it to the report canvas."""
    Chem.SanitizeMol(molecule)
    rdDepictor.Compute2DCoords(molecule)
    conformer = molecule.GetConformer()
    points = [conformer.GetAtomPosition(atom) for atom in range(molecule.GetNumAtoms())]
    left, right = min(point.x for point in points), max(point.x for point in points)
    bottom, top = min(point.y for point in points), max(point.y for point in points)
    middle_x, middle_y = (left + right) / 2, (bottom + top) / 2
    scale = min(620 / max(right - left, 1), 251 / max(top - bottom, 1))
    return [(365 + scale * (point.x - middle_x), 167.5 - scale * (point.y - middle_y)) for point in points]


def _draw_ordered_bond(canvas, start, end, order, start_gap, end_gap):
    length = dist(start, end)
    perpendicular = (-(end[1] - start[1]) / length, (end[0] - start[0]) / length)
    for line in range(order):
        offset = (2 * line - order + 1) * 2.2
        first = (start[0] + offset * perpendicular[0], start[1] + offset * perpendicular[1])
        second = (end[0] + offset * perpendicular[0], end[1] + offset * perpendicular[1])
        canvas.bond(first, second, start_gap, end_gap, width=2.2 if order == 1 else 1.65)


def _generic_diagram(formula: Formula) -> bytes:
    """Draw other scaffold topologies with the same colours and labels as the reference."""
    molecule = Chem.RWMol()
    labels = {}
    bonds = []
    rings = []

    def add_atom(text=None, colour=_POSITION):
        atom = molecule.AddAtom(Chem.Atom(0))
        if text:
            labels[atom] = (text, colour)
        return atom

    def connect(first, second, order=1):
        molecule.AddBond(first, second, Chem.BondType.SINGLE)
        bonds.append((first, second, order))

    indices = {}
    for atom, name in formula.labels.items():
        states = formula.states[atom]
        element, exocyclic = next(iter(states)) if len(states) == 1 else (name[0], None)
        indices[atom] = add_atom(f"{element}<sup>{name[1:]}</sup>")
        if exocyclic:
            connect(indices[atom], add_atom(exocyclic), 2)

    for (first, second), orders in formula.orders.items():
        order = min(orders) if orders in ({2}, {3}) else 1
        connect(indices[first], indices[second], order)

    core = formula.reference.core
    for cycle in nx.minimum_cycle_basis(core):
        if all(formula.orders[tuple(sorted(edge))] == {4} for edge in core.subgraph(cycle).edges):
            rings.append(([indices[atom] for atom in cycle], None))

    for atom in sorted(formula.substituent_positions):
        position = formula.labels[atom][1:]
        connect(indices[atom], add_atom(f"R<sup>{position}</sup>", _SUBSTITUENT))

    for (atom, role, slot), variants in sorted(formula.rings.items()):
        if slot != 1:
            continue
        anchor = indices[atom]
        position = formula.labels[atom][1:]
        if role == "linker" and not formula.methylene_linker:
            connect(anchor, add_atom(f"L<sup>{position}</sup>", _SUBSTITUENT))
            continue
        if role == "linker":
            linker = add_atom("CH<sub>2</sub>", _INK)
            connect(anchor, linker)
            anchor = linker
        branch_label = f"Ar<sup>{position}</sup>"
        sizes = {ring.aromatic_size for ring in variants}
        if len(sizes) == 1 and (size := next(iter(sizes))) in (5, 6):
            outline = [add_atom() for _ in range(size)]
            connect(anchor, outline[0])
            for first, second in zip(outline, outline[1:] + outline[:1], strict=True):
                connect(first, second)
            rings.append((outline, branch_label))
        else:
            connect(anchor, add_atom(branch_label, _SUBSTITUENT))

    coordinates = _layout_coordinates(molecule)
    font = min(17, min(dist(coordinates[first], coordinates[second]) for first, second, _ in bonds) * 0.30)
    canvas = _Canvas()
    for first, second, order in bonds:
        start, end = coordinates[first], coordinates[second]
        gap = min(font * 1.10, dist(start, end) * 0.41)
        _draw_ordered_bond(canvas, start, end, order, gap if first in labels else 0, gap if second in labels else 0)
    for ring, label in rings:
        polygon = [coordinates[atom] for atom in ring]
        centre = tuple(sum(axis) / len(polygon) for axis in zip(*polygon, strict=True))
        radius = min(dist(centre, point) for point in polygon) * 0.53
        canvas.dashed_circle(centre, radius)
        if label:
            canvas.label(label, centre, _SUBSTITUENT, min(font, radius * 0.70))
    for atom, (text, colour) in labels.items():
        canvas.label(text, coordinates[atom], colour, font)
    return canvas.png()


def draw_formula(formula: Formula) -> bytes:
    if _fits_reference(formula):
        return _reference_diagram(formula)
    return _generic_diagram(formula)
