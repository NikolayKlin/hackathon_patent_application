import unittest
from tempfile import NamedTemporaryFile

from rdkit import Chem

from src.backend.markush import build_options, select_markush
from src.backend.markush_split import compile_formula, decompose
from src.backend.markush_verify import compile_structure_rules, coverage_failure, rules_at_breadth


class MarkushTests(unittest.TestCase):
    def build_rules(self, *structures):
        molecules = {index: Chem.MolFromSmiles(text) for index, text in enumerate(structures, start=1)}
        members = [decompose(index, molecule) for index, molecule in molecules.items()]
        formula = compile_formula(members)
        return formula, compile_structure_rules(formula, members, molecules)

    def matches(self, formula, rules, structure, breadth="narrow"):
        molecule = Chem.MolFromSmiles(structure)
        definition = rules_at_breadth(rules, breadth)
        return coverage_failure(molecule, decompose(100, molecule), formula, definition) is None

    def build_from_sdf(self, *structures):
        with NamedTemporaryFile(suffix=".sdf", delete_on_close=False) as temporary:
            temporary.close()
            with Chem.SDWriter(temporary.name) as writer:
                for structure in structures:
                    writer.write(Chem.MolFromSmiles(structure))
            return build_options(temporary.name)

    def test_connections_inside_the_same_branch_are_checked(self):
        exact = "c1ccc(-c2ccccc2-c3ccccn3)cc1"
        changed = "c1ccc(Cc2ccccc2-c3ccccn3)cc1"
        formula, rules = self.build_rules(exact)
        self.assertTrue(self.matches(formula, rules, exact))
        for breadth in ("narrow", "medium", "wide"):
            self.assertFalse(self.matches(formula, rules, changed, breadth))

    def test_stereochemistry_isotopes_and_bond_orders_are_preserved(self):
        formula, rules = self.build_rules("C[C@H](F)c1ccccc1")
        self.assertTrue(self.matches(formula, rules, "c1ccccc1[C@@H](F)C"))
        self.assertFalse(self.matches(formula, rules, "C[C@@H](F)c1ccccc1", "wide"))
        formula, rules = self.build_rules("CCc1ccccc1")
        self.assertFalse(self.matches(formula, rules, "[2H]CCc1ccccc1", "wide"))
        self.assertFalse(self.matches(formula, rules, "C=Cc1ccccc1", "wide"))
        formula, rules = self.build_rules("C/C=C/c1ccccc1")
        self.assertFalse(self.matches(formula, rules, "C/C=C\\c1ccccc1", "wide"))

    def test_breadths_change_accepted_chain_lengths(self):
        formula, rules = self.build_rules("CCc1ccccc1")
        self.assertFalse(self.matches(formula, rules, "CCCc1ccccc1"))
        self.assertTrue(self.matches(formula, rules, "CCCc1ccccc1", "medium"))
        self.assertFalse(self.matches(formula, rules, "CCCCCCc1ccccc1", "medium"))
        self.assertTrue(self.matches(formula, rules, "CCCCCCc1ccccc1", "wide"))
        self.assertFalse(self.matches(formula, rules, "CCCCCCCc1ccccc1", "wide"))

    def test_narrow_scope_enforces_pairs_and_counts_unique_graphs(self):
        formula, rules = self.build_rules("Cc1nc(OC)ccc1", "Cc1nc(OC)ccc1", "CCc1nc(OCC)ccc1")
        self.assertEqual(rules["narrow_variant_count"], 2)
        self.assertFalse(self.matches(formula, rules, "Cc1nc(OCC)ccc1"))
        self.assertTrue(self.matches(formula, rules, "Cc1nc(OCC)ccc1", "medium"))

    def test_sdf_export_contains_one_formula_with_only_the_selected_rules(self):
        options = self.build_from_sdf("Cc1ccccc1", "Cc1ccccc1", "CCc1ccccc1")
        self.assertEqual(options["source"]["unique_structures"], 2)
        narrow = select_markush(options, "narrow")
        self.assertEqual(narrow["coverage"], {"covered": [1, 2, 3], "missing": []})
        self.assertEqual(narrow["breadth"]["variant_count"], 2)
        medium = select_markush(options, "medium")
        self.assertEqual(narrow["formula"]["diagram_png_base64"], medium["formula"]["diagram_png_base64"])
        profile = medium["formula"]["rules"]["scaffolds"][0]
        self.assertNotIn("combinations", profile)
        self.assertEqual(profile["sites"][0]["ranges"][0]["max_carbons"], 4)

    def test_no_export_when_a_source_structure_is_outside_the_common_scaffold(self):
        options = self.build_from_sdf("Cc1ccccc1", "C1CCCC1", "CCCO")
        for breadth in options["breadths"]:
            coverage = options["breadths"][breadth]["coverage"]
            self.assertEqual(coverage["covered"], [1])
            self.assertEqual([item["record_index"] for item in coverage["missing"]], [2, 3])
            with self.assertRaisesRegex(ValueError, "записи SDF: 2, 3"):
                select_markush(options, breadth)


if __name__ == "__main__":
    unittest.main()
