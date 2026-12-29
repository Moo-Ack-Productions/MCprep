# ##### BEGIN GPL LICENSE BLOCK #####
#
#  This program is free software; you can redistribute it and/or
#  modify it under the terms of the GNU General Public License
#  as published by the Free Software Foundation; either version 2
#  of the License, or (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this program; if not, write to the Free Software Foundation,
#  Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301, USA.
#
# ##### END GPL LICENSE BLOCK #####

import unittest

import bpy
import os

from MCprep_addon.util import nameGeneralize, move_assets_to_excluded_layer, SPAWNER_EXCLUDE

# TODO: restructure tests to be inside MCprep_addon to support rel imports.
# from . import test_runner
RUN_SLOW_TESTS = False

# Tests which cause some UI changes, such as opening webpages or folder opens.
RUN_UI_TESTS = False


class UtilOperatorsTest(unittest.TestCase):
    """Create tests for the util_operators.py file."""

    @classmethod
    def setUpClass(cls):
        bpy.ops.preferences.addon_enable(module="MCprep_addon")

    def test_improve_ui(self):
        res = bpy.ops.mcprep.improve_ui()
        self.assertEqual(res, {"CANCELLED"})  # Always returns this in bg mode

    # Cannot have the right context for this to run.
    # def test_open_preferences(self):
    #    res = bpy.ops.mcprep.open_preferences()
    #    self.assertEqual(res, {"FINISHED"})

    @unittest.skipUnless(RUN_UI_TESTS, "Skip UI: test_open_folder")
    def test_open_folder(self):
        folder = bpy.utils.script_path_user()
        self.assertTrue(os.path.isdir(folder), "Invalid target folder")
        res = bpy.ops.mcprep.openfolder(folder=folder)
        self.assertEqual(res, {"FINISHED"})

        with self.assertRaises(RuntimeError):
            res = bpy.ops.mcprep.openfolder(folder="/fake/folder")
            self.assertEqual(res, {"CANCELLED"})

    @unittest.skipUnless(RUN_UI_TESTS, "Skip UI: test_open_folder")
    def test_open_help(self):
        # Mocking not working this way when used on operators.
        # with mock.patch("bpy.ops.wm.url_open") as mock_open:
        res = bpy.ops.mcprep.open_help(url="https://theduckcow.com")
        self.assertEqual(res, {"FINISHED"})

    def test_name_generalize(self):
        """Tests the outputs of the generalize function"""

        test_sets = {
            "ab": "ab",
            "table.001": "table",
            "table.100": "table",
            "table001": "table001",
            "fire_0": "fire_0",
            # "fire_0_0001.png":"fire_0", not current behavior, but desired?
            "fire_0_0001": "fire_0",
            "fire_0_0001.001": "fire_0",
            "fire_layer_1": "fire_layer_1",
            "cartography_table_side1": "cartography_table_side1"
        }
        for key in list(test_sets):
            with self.subTest(key):
                res = nameGeneralize(key)
                self.assertEqual(
                    res, test_sets[key],
                    f"{key} converts to {res} and should be {test_sets[key]}")

    def test_move_assets_to_excluded_layer(self):
        """Coverage that move_assets_to_excluded_layer works across contexts"""
        scene_coll = bpy.context.scene.collection
        mesh = bpy.data.meshes.new("test_excl_mesh")
        created = [mesh.name]

        def new_coll(name):
            created.append(name)
            return bpy.data.collections.new(name)

        def new_obj(name, coll):
            created.append(name)
            obj = bpy.data.objects.new(name, mesh)
            coll.objects.link(obj)
            return obj

        def assert_hidden(obj):
            bpy.context.view_layer.update()
            self.assertFalse(
                obj.visible_get(view_layer=bpy.context.view_layer),
                f"{obj.name} should be hidden after exclusion")

        try:
            # group at scene root gets moved and hidden
            grp = new_coll("test_excl_grp")
            scene_coll.children.link(grp)
            obj1 = new_obj("test_excl_obj1", grp)
            move_assets_to_excluded_layer(bpy.context, [grp])
            exclude_coll = bpy.data.collections.get(SPAWNER_EXCLUDE)
            self.assertIsNotNone(exclude_coll)
            self.assertNotIn(grp.name, scene_coll.children)
            self.assertIn(grp.name, exclude_coll.children)
            assert_hidden(obj1)

            # Nested sub-collections stay nested under their moved parent,
            # regardless of list order (child-first and parent-first)
            for tag, order in (("pf", (0, 1)), ("cf", (1, 0))):
                with self.subTest(nested_order=tag):
                    grp3 = new_coll(f"test_excl_grp3_{tag}")
                    scene_coll.children.link(grp3)
                    sub3 = new_coll(f"test_excl_sub3_{tag}")
                    grp3.children.link(sub3)
                    obj3 = new_obj(f"test_excl_obj3_{tag}", sub3)
                    colls = [grp3, sub3]
                    move_assets_to_excluded_layer(
                        bpy.context, [colls[i] for i in order])
                    self.assertIn(grp3.name, exclude_coll.children)
                    self.assertIn(
                        sub3.name, grp3.children,
                        "sub-collection was flattened out of its parent")
                    assert_hidden(obj3)

            # Ensure e-running does not duplicate links or error
            move_assets_to_excluded_layer(bpy.context, [grp])
            self.assertEqual(
                list(exclude_coll.children).count(grp), 1,
                "group should only be linked once under Spawner Exclude")

            # None entries are skipped without error
            move_assets_to_excluded_layer(bpy.context, [None])
        finally:
            # Cleanup since other tests don't require clean scene, ensure this deos
            bpy.ops.wm.read_homefile(app_template="", use_empty=True)


if __name__ == '__main__':
    # TODO: restructure tests to be inside MCprep_addon to support rel imports.
    # args = test_runner.get_args()
    # RUN_SLOW_TESTS = args.speed == "slow"
    unittest.main(exit=False)
