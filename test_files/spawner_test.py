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

import math
import os
import unittest
from typing import List, Optional, Tuple  # noqa: UP035

import bpy
from mathutils import Matrix, Vector

from MCprep_addon import util

# Import internal math utilities to test them directly
from MCprep_addon.spawner.meshswap import math_utils


class BaseSpawnerTest(unittest.TestCase):

	@classmethod
	def setUpClass(cls):
		bpy.ops.preferences.addon_enable(module="MCprep_addon")

	def setUp(self):
		"""Clears scene and data between each test"""
		bpy.ops.wm.read_homefile(app_template="", use_empty=True)


class MobSpawnerTest(BaseSpawnerTest):
	"""Mob spawning related tests."""

	fast_mcmob_type: str = 'hostile/mobs - Rymdnisse.blend:/:endermite'

	def test_mob_spawner_append(self):
		"""Spawn mobs, reload mobs, etc"""
		res = bpy.ops.mcprep.reload_mobs()
		self.assertEqual(res, {'FINISHED'})

		# sample don't specify mob, just load whatever is first
		res = bpy.ops.mcprep.mob_spawner(
			mcmob_type=self.fast_mcmob_type,
			toLink=False,  # By design for this subtest
			clearPose=False,
			prep_materials=False
		)
		self.assertEqual(res, {'FINISHED'})

		# spawn with linking
		# try changing the folder
		# try install mob and uninstall

	def test_mob_spawner_linked(self):
		res = bpy.ops.mcprep.reload_mobs()
		self.assertEqual(res, {'FINISHED'})
		res = bpy.ops.mcprep.mob_spawner(
			mcmob_type=self.fast_mcmob_type,
			toLink=True,  # By design for this subtest
			clearPose=False,
			prep_materials=False)
		self.assertEqual(res, {'FINISHED'})

	def test_mob_spawner_relocate(self):
		res = bpy.ops.mcprep.reload_mobs()
		# Set cursor location.
		for method in ["Clear", "Offset"]:  # Cursor tested above
			res = bpy.ops.mcprep.mob_spawner(
				mcmob_type=self.fast_mcmob_type,
				relocation=method,
				toLink=False,
				clearPose=True,
				prep_materials=False)
			self.assertEqual(res, {'FINISHED'})

	def test_bogus_mob_spawn(self):
		"""Spawn mobs, reload mobs, etc"""
		res = bpy.ops.mcprep.reload_mobs()
		self.assertEqual(res, {'FINISHED'})

		# sample don't specify mob, just load whatever is first
		with self.assertRaises(TypeError):
			res = bpy.ops.mcprep.mob_spawner(
				mcmob_type="bogus"
			)

	# TODO: changing the folder, install / uninstall mob


class ItemSpawnerTest(BaseSpawnerTest):
	"""Item spawning related tests."""

	def test_item_spawner(self):
		"""Test item spawning and reloading"""
		scn_props = bpy.context.scene.mcprep_props

		pre_items = len(scn_props.item_list)
		bpy.ops.mcprep.reload_items()
		post_items = len(scn_props.item_list)

		self.assertEqual(pre_items, 0)
		self.assertGreater(post_items, 0, "No items loaded")
		self.assertGreater(post_items, 50,
						   "Too few items loaded, missing texturepack?")

		# spawn with whatever default index
		pre_objs = len(bpy.data.objects)
		bpy.ops.mcprep.spawn_item()
		post_objs = len(bpy.data.objects)

		self.assertGreater(post_objs, pre_objs, "No items spawned")
		self.assertEqual(post_objs, pre_objs + 1, "More than one item spawned")

		# test core useage on a couple of out of the box textures

		# test once with custom block
		# bpy.ops.mcprep.spawn_item_file(filepath=)

		# test with different thicknesses
		# test after changing resource pack
		# test that with an image of more than 1k pixels, it's truncated as expected
		# test with different

	def test_item_spawner_resize(self):
		"""Test spawning an item that requires resizing."""
		bpy.ops.mcprep.reload_items()

		# Create a tmp file
		tmp_img = bpy.data.images.new("tmp_item_spawn", 32, 32, alpha=True)
		tmp_img.filepath = os.path.join(bpy.app.tempdir, "tmp_item.png")
		tmp_img.save()

		# spawn with whatever default index
		pre_objs = len(bpy.data.objects)
		bpy.ops.mcprep.spawn_item_file(
			max_pixels=16,
			filepath=tmp_img.filepath
		)
		post_objs = len(bpy.data.objects)

		self.assertGreater(post_objs, pre_objs, "No items spawned")
		self.assertEqual(post_objs, pre_objs + 1, "More than one item spawned")

		# Now check that this item spawned has the expected face count.
		obj = bpy.context.object
		polys = len(obj.data.polygons)
		self.assertEqual(16, polys, "Wrong pixel scaling applied")


class EffectsSpawnerTest(BaseSpawnerTest):
	"""EffectsSpawning-related tests."""

	def test_particle_plane_effect_spawner(self):
		"""Test the particle plane variant of effect spawning works."""
		filepath = os.path.join(
			bpy.context.scene.mcprep_texturepack_path,
			"assets", "minecraft", "textures", "block", "dirt.png")
		res = bpy.ops.mcprep.spawn_particle_planes(filepath=filepath)

		self.assertEqual(res, {'FINISHED'})

	def test_img_sequence_effect_spawner(self):
		"""Ensures the image sequence variant of effect spawning works."""
		if bpy.app.version < (2, 81):
			self.skipTest("Disabled due to consistent crashing")

		scn_props = bpy.context.scene.mcprep_props
		etype = "img_seq"

		pre_count = len([
			x for x in scn_props.effects_list if x.effect_type == etype])
		bpy.ops.mcprep.reload_effects()
		post_count = len([
			x for x in scn_props.effects_list if x.effect_type == etype])

		self.assertEqual(pre_count, 0, "Should start with no effects loaded")
		self.assertGreater(post_count, 0,
						   "Should have more effects loaded after reload")

		# Find the one with at least 10 frames.
		effect_name = "Big smoke"
		effect = None
		for this_effect in scn_props.effects_list:
			if this_effect.effect_type != etype:
				continue
			if this_effect.name == effect_name:
				effect = this_effect

		self.assertTrue(
			effect, "Failed to fetch {} target effect".format(effect_name))

		res = bpy.ops.mcprep.spawn_instant_effect(effect_id=str(effect.index))
		self.assertEqual(res, {'FINISHED'})

		# TODO: Further checks it actually loaded the effect.

	@unittest.skipIf(bpy.app.version < (3, 0),
					 "Geonodes not supported pre 3.0")
	def test_geonode_effect_spawner(self):
		scn_props = bpy.context.scene.mcprep_props
		etype = "geo_area"

		pre_count = len([
			x for x in scn_props.effects_list if x.effect_type == etype])
		bpy.ops.mcprep.reload_effects()
		post_count = len([
			x for x in scn_props.effects_list if x.effect_type == etype])

		self.assertEqual(pre_count, 0, "Should start with no effects loaded")
		self.assertGreater(
			post_count, 0, "Should have more effects loaded after reload")

		effect = [x for x in scn_props.effects_list if x.effect_type == etype][0]
		res = bpy.ops.mcprep.spawn_global_effect(effect_id=str(effect.index))
		self.assertEqual(res, {'FINISHED'}, "Did not end with finished result")

		# TODO: Further checks it actually loaded the effect.
		# Check that the geonode inputs are updated.
		obj = bpy.context.object
		self.assertTrue(obj, "Geo node added object not selected")

		geo_nodes = [mod for mod in obj.modifiers if mod.type == "NODES"]
		self.assertTrue(geo_nodes, "No geonode modifier found")

		# Now validate that one of the settings was updated.
		# TODO: example where we assert the active effect `subpath` is non empty

	def test_particle_area_effect_spawner(self):
		"""Test the particle area variant of effect spawning works."""
		scn_props = bpy.context.scene.mcprep_props
		etype = "particle_area"

		pre_count = len([
			x for x in scn_props.effects_list if x.effect_type == etype])
		bpy.ops.mcprep.reload_effects()
		post_count = len([
			x for x in scn_props.effects_list if x.effect_type == etype])

		self.assertEqual(pre_count, 0, "Should start with no effects loaded")
		self.assertGreater(
			post_count, 0, "Should have more effects loaded after reload")

		effect = [x for x in scn_props.effects_list if x.effect_type == etype][0]
		res = bpy.ops.mcprep.spawn_global_effect(effect_id=str(effect.index))
		self.assertEqual(res, {'FINISHED'}, "Did not end with finished result")

		# TODO: Further checks it actually loaded the effect.

	def test_collection_effect_spawner(self):
		"""Test the collection variant of effect spawning works."""
		scn_props = bpy.context.scene.mcprep_props
		etype = "collection"

		pre_count = len([
			x for x in scn_props.effects_list if x.effect_type == etype])
		bpy.ops.mcprep.reload_effects()
		post_count = len([
			x for x in scn_props.effects_list if x.effect_type == etype])

		self.assertEqual(pre_count, 0, "Should start with no effects loaded")
		self.assertGreater(
			post_count, 0, "Should have more effects loaded after reload")

		init_objs = list(bpy.data.objects)

		effect = [x for x in scn_props.effects_list if x.effect_type == etype][0]
		res = bpy.ops.mcprep.spawn_instant_effect(
			effect_id=str(effect.index), frame=2)
		self.assertEqual(res, {'FINISHED'}, "Did not end with finished result")

		final_objs = list(bpy.data.objects)
		new_objs = list(set(final_objs) - set(init_objs))
		self.assertGreater(len(new_objs), 0, "didn't crate new objects")
		self.assertTrue(
			bpy.context.object in new_objs, "Selected obj is not a new object")

		is_empty = bpy.context.object.type == 'EMPTY'
		is_coll_inst = bpy.context.object.instance_type == 'COLLECTION'
		self.assertFalse(
			not is_empty or not is_coll_inst,
			"Didn't end up with selected collection instance")
		# TODO: Further checks it actually loaded the effect.


class ModelSpawnerTest(BaseSpawnerTest):
	"""ModelSpawning-related tests."""

	def test_model_spawner(self):
		"""Test model spawning and reloading"""
		scn_props = bpy.context.scene.mcprep_props

		pre_count = len(scn_props.model_list)
		res = bpy.ops.mcprep.reload_models()
		self.assertEqual(res, {'FINISHED'})
		post_count = len(scn_props.model_list)

		self.assertEqual(pre_count, 0,
						 "Should have opened new file with unloaded assets")
		self.assertGreater(post_count, 0, "No models loaded")
		self.assertGreater(post_count, 50,
						   "Too few models loaded, missing texturepack?")

		# spawn with whatever default index
		pre_objs = list(bpy.data.objects)
		res = bpy.ops.mcprep.spawn_model(
			filepath=scn_props.model_list[scn_props.model_list_index].filepath)
		self.assertEqual(res, {'FINISHED'})
		post_objs = list(bpy.data.objects)

		self.assertGreater(len(post_objs), len(pre_objs), "No models spawned")
		self.assertEqual(len(post_objs), len(pre_objs) + 1,
						 "More than one model spawned")

		# Test that materials were properly added.
		new_objs = list(set(post_objs) - set(pre_objs))
		model = new_objs[0]
		self.assertTrue(model.active_material, "No material on model")


class EntitySpawnerTest(BaseSpawnerTest):
	"""EntitySpawning-related tests."""

	def test_entity_spawner(self):
		scn_props = bpy.context.scene.mcprep_props

		pre_count = len(scn_props.entity_list)
		self.assertEqual(pre_count, 0,
						 "Should have opened new file with unloaded assets")
		bpy.ops.mcprep.reload_entities()
		post_count = len(scn_props.entity_list)

		self.assertGreater(post_count, 5, "Too few entities loaded")

		# spawn with whatever default index
		pre_objs = len(bpy.data.objects)
		bpy.ops.mcprep.entity_spawner()
		post_objs = len(bpy.data.objects)

		self.assertGreater(post_objs, pre_objs, "No entity spawned")
		# Test collection/group added
		# Test loading from file.


class MeshswapTest(BaseSpawnerTest):
    """Meshswap-related tests covering core operators, special geometry handlers, instancing, and unit logic."""

    _mineways_test_file = "mineways_test_separated_1_21.obj"
    _jmc2obj_test_file = "jmc2obj_test_1_21.obj"

    def _import_world_with_settings(
        self,
        file: str,
        select_obj_names: Optional[List[str]] = None,
        offset: Optional[Tuple[float, float, float]] = None,
    ) -> None:
        """
        Helper to import an obj file from the test_data directory and verify success.

        Args:
                        file (str): The filename of the '.obj' world file to import.
                        select_obj_names (Optional[List[str]]): If provided, will select only these objects after world import. If None, all imported objects will be selected as default behavior of 'import_world_split'.
                        offset (Optional[Tuple[float, float, float]]): The offset to apply to the imported world.
        """
        testdir = os.path.dirname(__file__)
        obj_path = os.path.join(testdir, "test_data", file)

        # Fails the test immediately if the file is missing from the repo
        self.assertTrue(
            os.path.isfile(obj_path), f"Obj file missing: {obj_path}, {file}"
        )

        res = bpy.ops.mcprep.import_world_split(filepath=obj_path)
        self.assertEqual(res, {"FINISHED"})
        self.assertGreater(len(bpy.data.objects), 0, "Should have imported objects")
        self.assertGreater(len(bpy.data.materials), 0, "Should have imported materials")

        if offset:
            for obj in bpy.context.selected_objects:
                obj.location += Vector(offset)
            bpy.context.view_layer.update()

        if select_obj_names:
            bpy.ops.object.select_all(action="DESELECT")
            for obj_name in select_obj_names:
                target_obj = bpy.data.objects.get(obj_name)
                self.assertIsNotNone(
                    target_obj,
                    f"Specified object '{obj_name}' not found in imported world",
                )
                target_obj.select_set(True)
            bpy.context.view_layer.objects.active = target_obj

    @unittest.skip("Only needs to run once")
    def test_grid_calculation(self):
        """Test the internal grid orientation estimation and subgrid offset math."""
        # Create a plane off-grid (shifted by 0.25 on Z) and rotated 35 degrees
        bpy.ops.mesh.primitive_plane_add(
            size=1.0, location=(0.0, 0.0, 0.25), rotation=(math.radians(35), 0, 0)
        )
        obj = bpy.context.active_object
        bpy.context.view_layer.update()

        sample_polys = math_utils._sample_polygons(obj)

        # 1. Test Grid Orientation Estimation
        grid_to_world = math_utils.calculate_grid_orientation(obj, sample_polys)
        self.assertIsInstance(
            grid_to_world, Matrix, "Grid orientation failed to generate"
        )
        self.assertEqual(len(grid_to_world), 3, "Grid orientation is not a 3x3 matrix")

        # 2. Test Subgrid Offset (Fractional spatial remainder)
        world_to_grid = grid_to_world.inverted()
        local_to_grid_transform = (
            math_utils.get_transform_matrix(world_to_grid) @ obj.matrix_world
        )

        subgrid_offset = math_utils.calculate_subgrid_offset(
            sample_polys, local_to_grid_transform, 1.0
        )

        self.assertIsInstance(
            subgrid_offset, Vector, "Subgrid offset failed to generate"
        )

        # The phase must be XXXX to correctly reflect the 0.25 offset and 35 degree rotation specified when creating primitive_plane_add()
        self.assertEqual(
			subgrid_offset, Vector((0.0000, 0.1434, 0.2048)),
            "Subgrid offset failed to detect the spatial fractional remainder"
        )

    def test_meshswap_mass_block_special_handlers(self):
        """Test all specialized block placement logic handlers and double-block culling."""
        self._import_world_with_settings(self._mineways_test_file)

        res = bpy.ops.mcprep.meshswap()
        self.assertEqual(res, {"FINISHED"}, "Meshswap operator failed to complete")

        swapped_col = bpy.data.collections.get("Swapped Blocks")
        self.assertIsNotNone(swapped_col, "Swapped Blocks collection was not created")

        spawned_names = [o.name.lower() for o in swapped_col.objects]

        # Double Blocks Test: Sunflowers are two blocks tall in the obj.
        # Meshswap should cull the top half and spawn exactly 1 instance, not 2.
        # NOTE: There are two sunflower blocks in the `_mineways_test_file`, so checking for 2 instances
        sunflower_count = sum(1 for name in spawned_names if "sunflower" in name)
        self.assertEqual(
            sunflower_count,
            2,
            "Double block culling failed; expected exactly 1 sunflower",
        )

        # Confirm various handlers triggered by verifying specific assets spawned
        expected_keywords = ["door", "torch", "chest", "grass"]  # "trapdoor" when added to test data
        for kw in expected_keywords:
            found = any(kw in name for name in spawned_names)
            self.assertTrue(
                found,
                f"Special handler test failed: could not find spawned block for '{kw}'",
            )

    def test_meshswap_exporters(self):
        """Test exporter adaptations (Mineways vs jMC2Obj) for material stripping and offsets."""
        addon_prefs = util.get_user_preferences(bpy.context)

        configs = [
            ("Mineways", self._mineways_test_file),
            ("jmc2obj", self._jmc2obj_test_file),
        ]

        exporter_z_locs = {}

        for exporter, filename in configs:
            with self.subTest(exporter=exporter):
                # Clean scene for the subtest iteration
                bpy.ops.wm.read_homefile(app_template="", use_empty=True)
                addon_prefs.MCprep_exporter_type = exporter

                # Target ONLY the specific torch object to prevent wasting time on other geometry
                target_name = (
                    "torch" if exporter == "Mineways" else "minecraft_block-torch"
                )

                # jMC2Obj imported worlds natively place blocks shifted compared to Mineways grids.
                # We offset this specific target object before swapping.
                offset = (0.5, -0.5, 0.5) if exporter == "jmc2obj" else None

                self._import_world_with_settings(
                    filename, select_obj_names=[target_name], offset=offset
                )

                # Run the meshswap operator
                res = bpy.ops.mcprep.meshswap()
                self.assertEqual(res, {"FINISHED"})

                # Find the specific test torch among multiple imported torch meshes spatially after swapping.
                expected_test_pos = (
                    -3.1315,
                    4.5,
                    5.5363,
                )  # Adjust to your exact test torch coordinates in the .obj file

                swapped_col = bpy.data.collections.get("Swapped Blocks")
                self.assertIsNotNone(swapped_col)

                swapped_torches = [
                    obj for obj in swapped_col.objects if "torch" in obj.name.lower()
                ]
                self.assertGreater(
                    len(swapped_torches),
                    0,
                    f"Failed to spawn any torches for {exporter}",
                )

                # Dynamically find the swapped torch closest to the expected location
                from mathutils import Vector

                swapped_torch_asset = min(
                    swapped_torches,
                    key=lambda o: (o.location - Vector(expected_test_pos)).length,
                )
                self.assertIsNotNone(
                    swapped_torch_asset,
                    f"Failed to find matching swapped torch for {exporter}",
                )

                # Save the Z coordinate to compare later
                exporter_z_locs[exporter] = swapped_torch_asset.location.z

        # Final verification: Do both Mineways and jMC2Obj result in the same Z position after meshswap?
        if "Mineways" in exporter_z_locs and "jmc2obj" in exporter_z_locs:
            diff = exporter_z_locs["jmc2obj"] - exporter_z_locs["Mineways"]
            self.assertAlmostEqual(
                diff,
                0.0,
                delta=0.001,
                msg="jMC2Obj torch Z position does not match Mineways Z position. Mineways Z: {}, jMC2Obj Z: {}, Diff: {}".format(
                    exporter_z_locs["Mineways"], exporter_z_locs["jmc2obj"], diff
                ),
            )

    def test_meshswap_operator_options(self):
        """Test the Join Mesh and Dupliverts parameters of the mass Meshswap operator."""

        # 1. Join Mesh Subtest
        with self.subTest(option="join_mesh"):
            bpy.ops.wm.read_homefile(app_template="", use_empty=True)
            self._import_world_with_settings(
                self._mineways_test_file, select_obj_names=["vine"]
            )

            res = bpy.ops.mcprep.meshswap(meshswap_join=True)
            self.assertEqual(res, {"FINISHED"})

            swapped_col = bpy.data.collections.get("Swapped Blocks")
            joined_objs = [
                o for o in swapped_col.objects if o.name.startswith("Joined_")
            ]

            self.assertGreater(len(joined_objs), 0, "No joined meshes were created")
            for obj in joined_objs:
                self.assertGreater(
                    len(obj.data.polygons), 0, "Joined mesh has no geometry"
                )

        # 2. Dupliverts Subtest
        with self.subTest(option="dupliverts"):
            bpy.ops.wm.read_homefile(app_template="", use_empty=True)
            self._import_world_with_settings(
                self._mineways_test_file,
                select_obj_names=["sea_lantern", "crafting_table_top"],
            )

            res = bpy.ops.mcprep.meshswap(use_dupliverts=True, dupli_type="FACES")
            self.assertEqual(res, {"FINISHED"})

            swapped_col = bpy.data.collections.get("Swapped Blocks")
            instancers = [
                o for o in swapped_col.objects if o.name.startswith("MS_Dupli_")
            ]

            self.assertGreater(
                len(instancers), 0, "No duplivert instancer meshes found"
            )

            # Test sea_lantern instancer for correct type [vertices] and proxy child
            sea_lantern_inst = next(
                (inst for inst in instancers if "MS_Dupli_sea_lantern" == inst.name),
                None,
            )

            self.assertIsNotNone(
                sea_lantern_inst, "Failed to find sea_lantern instancer"
            )
            self.assertEqual(
                sea_lantern_inst.instance_type,
                "VERTS",
                "MS_Dupli_sea_lantern Instancer is not set to VERTS",
            )

            # Verify it has a proxy child asset
            proxy_children = [
                c for c in sea_lantern_inst.children if c.name.startswith("proxy_")
            ]
            self.assertGreater(len(proxy_children), 0, "Instancer has no proxy child")

            # Test MS_Dupli_crafting_table for correct type [faces] and proxy child
            crafting_table_inst = next(
                (inst for inst in instancers if "MS_Dupli_crafting_table" == inst.name),
                None,
            )

            self.assertIsNotNone(
                crafting_table_inst, "Failed to find crafting_table instancer"
            )
            self.assertEqual(
                crafting_table_inst.instance_type,
                "FACES",
                "MS_Dupli_crafting_table Instancer is not set to FACES",
            )

            # Verify it has a proxy child asset
            proxy_children = [
                c for c in crafting_table_inst.children if c.name.startswith("proxy_")
            ]
            self.assertGreater(len(proxy_children), 0, "Instancer has no proxy child")

    def test_meshswap_spawner_normal(self):
        """Confirm default Spawner deduplication logic and mesh-data sharing."""
        # Spawn two objects that share a dependency (tall_grass_influence)
        bpy.ops.mcprep.meshswap_spawner(block="short_grass")
        placed_short = bpy.context.active_object

        bpy.ops.mcprep.meshswap_spawner(block="tall_grass")

        exclude_col = bpy.data.collections.get("MCprep_MeshSwap_Assets")
        self.assertIsNotNone(exclude_col, "Exclude collection missing")

        # 1. Confirm Deduplication
        # 'tall_grass_influence.001' should have been caught and remap-deleted
        self.assertIsNone(
            bpy.data.objects.get("tall_grass_influence.001"),
            "Deduplication failed: .001 dependency was not remapped and removed",
        )
        self.assertIsNotNone(
            bpy.data.objects.get("tall_grass_influence"),
            "Base dependency missing from library",
        )

        # 2. Confirm Mesh Sharing
        hidden_short = exclude_col.objects.get("short_grass")
        self.assertIsNotNone(
            hidden_short, "Source object missing in exclude collection"
        )
        self.assertEqual(
            placed_short.data,
            hidden_short.data,
            "Placed object does not share mesh memory pointer with source object",
        )

    def test_meshswap_spawner_link(self):
        """Confirm Link Assets option correctly uses external libraries and Collection Instances."""
        res = bpy.ops.mcprep.meshswap_spawner(block="chest", link_assets=True)
        self.assertEqual(res, {"FINISHED"})

        placed_obj = bpy.context.active_object
        exclude_col = bpy.data.collections.get("MCprep_MeshSwap_Assets")

        # Find the internal linked chest collection
        chest_source_col = None
        for child in exclude_col.children:
            if child.name.lower().startswith("chest"):
                chest_source_col = child
                break

        self.assertIsNotNone(
            chest_source_col, "Chest collection missing from exclude col"
        )

        # 1. Confirm Exclude collection assets are Linked (not Appended)
        self.assertIsNotNone(
            chest_source_col.library,
            "Source collection is not a linked external library",
        )
        for obj in chest_source_col.objects:
            self.assertIsNotNone(
                obj.library, f"Object {obj.name} in source collection is not linked"
            )

        # 2. Confirm Placed block is a Collection Instance
        self.assertEqual(
            placed_obj.instance_type,
            "COLLECTION",
            "Placed object is not a Collection Instance",
        )
        self.assertEqual(
            placed_obj.instance_collection,
            chest_source_col,
            "Placed instance does not point to the correct linked collection",
        )

    @unittest.skip("Smoker Not Added to Meshswap.blend file yet")
    def test_meshswap_spawner_make_real(self):
        """Confirm Make Real unpacks collections, preserves hierarchy, and remaps nested pointers."""
        res = bpy.ops.mcprep.meshswap_spawner(block="smoker", make_real=True)
        self.assertEqual(res, {"FINISHED"})

        placed_objs = bpy.context.selected_objects

        # 1. Confirm Made Real (No collection instances)
        for obj in placed_objs:
            self.assertNotEqual(
                obj.instance_type,
                "COLLECTION",
                "Make Real failed: Found a collection instance",
            )

        # Extract specific Smoker components dynamically (ignoring suffixes like .001)
        # Update base filter to grab 'smoker' but explicitly ignore parts of it like the door, handle, uvfix, and logs
        door = next(
            (
                o
                for o in placed_objs
                if "smokerdoor" in o.name.lower()
                and "handle" not in o.name.lower()
                and "uvfix" not in o.name.lower()
            ),
            None,
        )
        base = next(
            (
                o
                for o in placed_objs
                if "smoker" in o.name.lower()
                and "door" not in o.name.lower()
                and "log" not in o.name.lower()
            ),
            None,
        )
        handle = next((o for o in placed_objs if "handle" in o.name.lower()), None)
        door_uv_empty = next(
            (o for o in placed_objs if "uvfix" in o.name.lower()), None
        )

        self.assertIsNotNone(
            door, f"Make Real target SmokerDoor not found in {placed_objs}"
        )
        self.assertIsNotNone(
            base, f"Make Real target SmokerBase not found in {placed_objs}"
        )
        self.assertIsNotNone(
            handle, f"Make Real target SmokerDoorHandle not found in {placed_objs}"
        )

        # 2. Confirm Hierarchy is preserved
        self.assertEqual(
            door.parent, base, "Parent hierarchy was broken during Make Real"
        )

        # 3. Confirm Pointer Remapping (Modifiers targeting other objects)
        hook_mod = door.modifiers.get("Hook")
        uv_mod = door.modifiers.get("UVProject")

        self.assertIsNotNone(hook_mod, "Hook modifier missing from door")
        self.assertIsNotNone(uv_mod, "UVProject modifier missing from door")

        # Standard pointer property
        self.assertEqual(
            hook_mod.object,
            handle,
            "Hook modifier did not remap pointer to the new made-real handle",
        )

        # Nested RNA collection pointer property
        self.assertGreater(
            len(uv_mod.projectors), 0, "UVProject modifier has no projectors"
        )

        self.assertEqual(
            uv_mod.projectors[0].object,
            door_uv_empty,
            "UVProject modifier did not remap nested collection pointer to the new doorUVEmpty",
        )


if __name__ == '__main__':
	unittest.main(exit=False)
