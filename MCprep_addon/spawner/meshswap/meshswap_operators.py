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


import os
import time
from typing import Dict, List, Optional, Tuple

import bpy
from bpy.types import Context, Object
from mathutils import Euler, Vector

from ... import tracking, util
from ...conf import env
from . import meshswap_config as cfg
from .asset_io import checkExternal, index_external_assets
from .blender_utils import (
	clean_mesh_geometry,
	compute_asset_local_bounds,
	create_collection_instance,
	delete_faces_batch,
	delete_objects_batch,
	duplicate_object,
	get_exclude_collection,
	get_or_create_collection,
	is_obj_atlas_export,
	prep_obj_list,
	set_noswap_flag,
	spawn_make_real,
)
from .candidate_resolver import (
	apply_custom_culling,
	filter_double_blocks,
	handle_special_blocks,
	resolve_candidates,
)
from .clustering import merge_coordinates
from .debug import debug_log, print_debug_json
from .instancer import add_instances_with_transforms
from .math_utils import build_grid_mapper
from .models import (
	AssetProperties,
	AssetSourceType,
	InstanceSpawnConfig,
	LoadedAssetsCache,
	SwapSession,
	external_asset_index,
)
from .orientation import (
	analyze_asset_capabilities,
	calculate_block_transform,
	get_first_mesh,
)
from .scanner import (
	prepare_materials,
	scan_object_faces,
)

# =============================================================================
# UI LIST HANDLERS & CALLBACKS
# =============================================================================

def getMeshswapList(context: Context) -> List[Tuple[str, str, str]]:
	"""Only used for UI drawing of enum menus, full list."""
	if not context.scene.mcprep_props.meshswap_list:
		updateMeshswapList(context)
	return [
		(item.block, item.name.title(), f"Place {item.name}")
		for item in context.scene.mcprep_props.meshswap_list
	]


def update_meshswap_path(self, context: Context) -> None:
	"""For UI list path callback"""
	env.log("Updating meshswap path", vv_only=True)
	abspath = bpy.path.abspath(context.scene.meshswap_path)
	if not context.scene.meshswap_path.lower().endswith('.blend'):
		print("Meshswap file is not a .blend, and should be")
	if not os.path.isfile(abspath):
		print("Meshswap blend file does not exist")
	updateMeshswapList(context)


def updateMeshswapList(context: Context) -> None:
	"""Updates the UI list of available meshswap assets."""
	ui_list = context.scene.mcprep_props.meshswap_list
	ui_list.clear()

	meshswap_file = bpy.path.abspath(context.scene.meshswap_path)
	if not os.path.isfile(meshswap_file):
		print("Invalid meshswap blend file path")
		return

	cache = index_external_assets(context)
	seen_names = set()
	formatted_items = []

	for item_type, items in (("collection", cache.collections), ("object", cache.objects)):
		for name in filter(None, items):
			gen_name = name.lower().strip()
			if gen_name not in seen_names:
				seen_names.add(gen_name)
				formatted_items.append((item_type, name, name.title(), f"Place {name} {item_type}"))

	# Sort alphabetically by the Title and apply to the UI
	for item_type, name, title, desc in sorted(formatted_items, key=lambda item: item[1].lower()):
		new_item = ui_list.add()
		new_item.method, new_item.block, new_item.name, new_item.description = item_type, name, title, desc


# =============================================================================
# BLENDER OPERATORS
# =============================================================================

class MCPREP_OT_meshswap_path_reset(bpy.types.Operator):
	"""Reset the spawn path to the default specified in the addon preferences panel"""
	bl_idname = "mcprep.meshswap_path_reset"
	bl_label = "Reset meshswap path"
	bl_options = {'REGISTER', 'UNDO'}

	@tracking.report_error
	def execute(self, context):

		addon_prefs = util.get_user_preferences(context)
		context.scene.meshswap_path = addon_prefs.meshswap_path
		updateMeshswapList(context)
		return {'FINISHED'}


class MCPREP_OT_meshswap_spawner(bpy.types.Operator):
	"""Instantly spawn built-in meshswap blocks into a scene"""
	bl_idname = "mcprep.meshswap_spawner"
	bl_label = "Meshswap Spawner"
	bl_options = {'REGISTER', 'UNDO'}

	def swap_enum(self, context):
		return getMeshswapList(context)

	block: bpy.props.EnumProperty(items=swap_enum, name="Meshswap block")

	link_assets: bpy.props.BoolProperty(
		name="Link assets",
		default=False,
		description="Link collections/objects instead of appending"
	)

	location: bpy.props.FloatVectorProperty(default=(0, 0, 0), name="Location")

	rotation: bpy.props.FloatVectorProperty(
		name="Rotation",
		default=(0, 0, 0),
		subtype='EULER',
		description="Spawn rotation"
	)

	prep_materials: bpy.props.BoolProperty(
		name="Prep materials",
		default=False,
		description="Run prep materials on objects after appending"
	)

	snapping: bpy.props.EnumProperty(
		name="Snapping",
		items=[
			("offset", "Snap offset", "Align the asset's bottom-center flush with the target location"),
			("center", "Snap center", "Align the asset's bounding-box center to the target location"),
			("none", "No snap", "Keep exact location"),
			("placement_offset_only", "Include placement offset only", "Keep exact location with asset's placement offset applied")
		],
		default="offset",
		description="How to align the spawned asset relative to the target location",
	)

	make_real: bpy.props.BoolProperty(
		name="Make real",
		default=False,  # TODO: make True once able to retain animations like fire
		description="Automatically make asset a independent real object/s",
	)

	@classmethod
	def poll(cls, context):
		return context.mode == 'OBJECT'

	def invoke(self, context, event):
		return context.window_manager.invoke_props_dialog(
			self, width=400 * util.ui_scale()
		)

	def draw(self, context):
		layout = self.layout

		# --- Section: Asset Selection ---
		asset_box = layout.box()
		asset_box.label(text="Asset Selection", icon='MESH_CUBE')
		asset_box.prop(self, "block", text="")

		layout.separator()

		# --- Section: Instancing & Materials ---
		inst_box = layout.box()
		inst_box.label(text="Instancing & Materials", icon='PROPERTIES')

		row = inst_box.row()
		row.prop(self, "link_assets", text="Link Assets", icon='LINKED')
		row.prop(self, "prep_materials", text="Prep Materials", icon='MATERIAL')

		row_real = inst_box.row()
		row_real.active = not self.link_assets
		row_real.prop(self, "make_real", text="Make Real", icon='MESH_DATA')

		layout.separator()

		# --- Section: Transform & Snapping ---
		trans_box = layout.box()
		trans_box.label(text="Transform & Snapping", icon='TRANSFORM_ORIGINS')

		row = trans_box.row()
		row.prop(self, "snapping", text="Snapping", icon='SNAP_GRID')

		col = trans_box.column(align=True)
		col.prop(self, "location", text="Location")
		col.prop(self, "rotation", text="Rotation")


	track_function = "meshswapSpawner"
	track_param = None

	@tracking.report_error
	def execute(self, context):
		# -- Initialize --
		exclude_col = get_exclude_collection(context)
		addon_prefs = util.get_user_preferences(context)
		exporter = addon_prefs.MCprep_exporter_type

		session = SwapSession(
			context=context,
			external_lib_index=index_external_assets(context),
			loaded_assets=LoadedAssetsCache.build(exclude_col),
			exporter=exporter,
			link_assets=self.link_assets,
			make_real=self.make_real
		)

		# -- Retrieve Asset Properties/calculate Transforms --
		props = checkExternal(session, self.block)
		if not props:
			self.report({"ERROR"}, f"Failed to retrieve or import asset: {self.block}")
			return {"CANCELLED"}

		loc = Vector(self.location)
		rot_euler = Euler(self.rotation)
		rot_mat = rot_euler.to_matrix().to_4x4()

		if self.snapping == "none":
			props.placement_offset = Vector((0, 0, 0))
		elif self.snapping != "placement_offset_only":
			bounds = compute_asset_local_bounds(props, make_real=self.make_real)
			if bounds is not None:
				bbox_min, bbox_max = bounds
				bbox_center = (bbox_min + bbox_max) * 0.5
				if self.snapping == "center":
					props.placement_offset = bbox_center
				elif self.snapping == "offset":
					props.placement_offset = Vector((bbox_center.x, bbox_center.y, bbox_min.z))


		if props.placement_offset.length_squared > 0:
			loc -= rot_mat @ props.placement_offset

		# -- Spawn --
		target_col = context.collection
		if target_col == context.scene.collection:
			placed_col_name = "Placed Blocks"
			target_col = get_or_create_collection(placed_col_name, context.scene.collection)

		spawned_objects = []

		# A. INSTANCED SPAWN
		if not self.make_real:
			if props.asset_type == AssetSourceType.COLLECTION:
				new_ob = create_collection_instance(
					instance_name=props.collection.name,
					source_coll=props.collection,
					move_to_col=target_col,
					loc=loc,
					rot=rot_euler,
				)
			else:
				new_ob = duplicate_object(
					props.object, duplicate_data=False, loc=loc, rot=rot_euler
				)
				props.strip_custom_properties(new_ob)
				target_col.objects.link(new_ob)
			spawned_objects.append(new_ob)

		# B. MAKE REAL SPAWN
		else:
			spawned_objects.extend(
				spawn_make_real(props, target_col, loc, rot_mat)
			)

		# -- Finalize --
		for obj in spawned_objects:
			set_noswap_flag(obj)

		bpy.ops.object.select_all(action='DESELECT')
		for obj in spawned_objects:
			obj.select_set(True)

		context.view_layer.objects.active = spawned_objects[0]

		if self.prep_materials:
			bpy.ops.mcprep.prep_materials(
				autoFindMissingTextures=False,
				improveUiSettings=False,
				skipUsage=True,
			)

		swap_type = 'group' if props.asset_type == AssetSourceType.COLLECTION else 'object'
		self.track_param = f"{swap_type}/{self.block}"

		session.clear()
		return {'FINISHED'}


class MCPREP_OT_reload_meshswap(bpy.types.Operator):
	"""Force reload the MeshSwap objects and cache."""
	bl_idname = "mcprep.reload_meshswap"
	bl_label = "Reload MeshSwap"

	@tracking.report_error
	def execute(self, context):
		t0 = time.perf_counter()
		if not context.scene.meshswap_path.lower().endswith('.blend'):
			self.report({'WARNING'}, "Meshswap file must be a .blend, try resetting")
		elif not os.path.isfile(bpy.path.abspath(context.scene.meshswap_path)):
			self.report({'WARNING'}, "Meshswap blend file does not exist")

		# still reload even with above issues, cache/UI should be cleared
		index_external_assets(context, clear=True)
		updateMeshswapList(context)

		print(f"MeshSwap cache reloaded in {time.perf_counter() - t0:.2f} seconds")

		return {'FINISHED'}


class MCPREP_OT_meshswap(bpy.types.Operator):
	"""Swap minecraft objects from world imports for custom 3D models."""
	bl_idname = "mcprep.meshswap"
	bl_label = "Mesh Swap"
	bl_options = {'REGISTER', 'UNDO'}

	# Properties
	meshswap_join: bpy.props.BoolProperty(
		name="Join same blocks",
		default=False,
		description="Join together swapped blocks of the same type into a single mesh"
	)

	use_dupliverts: bpy.props.BoolProperty(
		name="Use dupliverts (faster)",
		default=False,
		description="Use dupliverts to add meshes for performance and stability for large amounts of blocks"
	)

	dupli_type: bpy.props.EnumProperty(
	name="Dupli Type",
	description="Method of instancing",
	items=[
		('VERTS', "Vertices", "Fastest, no orientation support"),
		('FACES', "Faces", "Supports orientation")
	],
	default='FACES'
)

	link_assets: bpy.props.BoolProperty(
		name="Link assets",
		default=False,
		description="Link collections/objects instead of appending"
	)

	prep_materials: bpy.props.BoolProperty(
		name="Prep materials",
		default=False,
		description="Automatically apply prep materials to blocks added"
	)

	make_real: bpy.props.BoolProperty(
		name="Make Real",
		default=False,
		description="Automatically make asset a independent real object/s | WARNING: Highly inefficient for bulk swapping!",
	)

	separate_swapped_faces: bpy.props.BoolProperty(
		name="Separate Swapped Faces",
		default=False,
		description="Splits swapped faces into a new separate object instead of deleting them"
	)

	exporter_used: Optional[str] = None

	@classmethod
	def poll(cls, context):
		return context.mode == 'OBJECT'

	def invoke(self, context, event):
		return context.window_manager.invoke_props_dialog(
			self, width=400 * util.ui_scale()
		)

	def draw(self, context):
		layout = self.layout

		# --- Section: MeshSwap Settings ---
		main_box = layout.box()
		main_box.label(text="MeshSwap Settings", icon='PROPERTIES')

		# 1. Performance Row
		# Properties related to optimization
		row = main_box.row()

		rowJoin = row.row()
		rowJoin.active = not self.use_dupliverts
		rowJoin.prop(self, "meshswap_join", text="Join Mesh", icon='AUTOMERGE_ON')

		rowDupli = row.row()
		rowDupli.prop(self, "use_dupliverts", text="Use Dupliverts", icon='DUPLICATE')

		# Row 2: Sub-options (Grayed out if Dupliverts is off)
		dupli_col = main_box.column(align=True)
		dupli_col.active = self.use_dupliverts
		split = dupli_col.split(factor=0.4)
		split.label(text="Instancing Method:")
		split.prop(self, "dupli_type", text="")

		main_box.separator()

		# 3. Asset & Material Row
		row = main_box.row()

		rowlink = row.row()
		rowlink.active = not self.meshswap_join
		rowlink.prop(self, "link_assets", text="Link Assets", icon='LINKED')

		row.prop(self, "prep_materials", text="Prep Materials", icon='MATERIAL')

		# 4. Make Real Row
		row_real = main_box.row()
		row_real.active = not (self.meshswap_join or self.use_dupliverts or self.link_assets)
		row_real.prop(self, "make_real", text="Make Real", icon='MESH_DATA')

		# 5. Cleanup Row
		row_cleanup = main_box.row()
		row_cleanup.prop(self, "separate_swapped_faces", text="Separate Swapped Faces", icon='MESH_CUBE')

		layout.separator()

		# --- Section: Warnings ---
		total_faces = sum(
			len(obj.data.polygons)
			for obj in context.selected_objects
			if obj.type == "MESH")

		non_atlas_count = sum(
			1 for obj in context.selected_objects
			if obj.type == "MESH" and not is_obj_atlas_export(obj))

		# --- Atlas Compatibility Warning ---
		if non_atlas_count > 0:
			warn_box = layout.box()
			warn_box.alert = True

			col = warn_box.column(align=True)
			col.label(
				text=f"Atlas Export Warning | {non_atlas_count} non-atlas object{'s'[: non_atlas_count ^ 1]} selected.",
				icon="ERROR",
			)

			# Message Box
			msg_sub = col.column(align=True)
			msg_sub.scale_y = 0.95
			msg_sub.label(text="Certain blocks may not be placed correctly.", icon='BLANK1')

			# Help link
			row = col.row()
			row.alert = False
			row.operator("mcprep.open_help", text="Help: Common Errors", icon="QUESTION"
			).url = "https://github.com/TheDuckCow/MCprep/blob/master/docs/common_errors.md#common-error-messages-and-what-they-mean"

		FACE_THRESHOLD = 50000

		if total_faces > FACE_THRESHOLD:
			warn_box = layout.box()
			warn_box.alert = True

			col = warn_box.column(align=True)
			col.label(text=f"Performance Warning ({total_faces:,} faces)", icon='ERROR')

			# Message Box
			msg_sub = col.column(align=True)
			msg_sub.scale_y = 0.8
			msg_sub.label(text="Large selections may impact viewport performance.", icon="BLANK1")

			col.separator()
			col.label(text="Optimization Tips:", icon='INFO')

			# Tips Box
			tip_sub = col.column(align=True)
			tip_sub.scale_y = 0.8
			tip_sub.label(text="- Swap a smaller area closer to the camera.", icon="BLANK1")

			# Only suggest Dupliverts if they aren't using them!
			if not self.use_dupliverts:
				tip_sub.separator()
				tip_sub.label(text="- Enable 'Dupliverts' to optimize heavy loads", icon='BLANK1')

	track_function = "meshswap"

	@tracking.report_error
	def execute(self, context):
		t0 = time.perf_counter()

		direc = bpy.path.abspath(context.scene.meshswap_path)
		if not direc.lower().endswith('.blend'):
			self.report({'WARNING'}, "Meshswap file must be a .blend file!")
			bpy.ops.mcprep.prompt_reset_spawners('INVOKE_DEFAULT')
			return {'CANCELLED'}

		if not os.path.isfile(direc):
			self.report({'WARNING'}, "Meshswap blend file not found!")
			bpy.ops.mcprep.prompt_reset_spawners('INVOKE_DEFAULT')
			return {'CANCELLED'}

		# --- Initialize ---

		total_swapped_instances = 0

		swap_source_objects = prep_obj_list(context)
		if not swap_source_objects:
			self.report({'ERROR'}, "No selected mesh objects found to process.")
			return {'CANCELLED'}

		exclude_col = get_exclude_collection(context)
		addon_prefs = util.get_user_preferences(context)
		self.exporter_used = addon_prefs.MCprep_exporter_type

		session = SwapSession(
			context=context,
			external_lib_index=index_external_assets(context),
			loaded_assets=LoadedAssetsCache.build(exclude_col),
			exporter=self.exporter_used,
			meshswap_join=self.meshswap_join,
			use_dupliverts=self.use_dupliverts,
			dupli_type=self.dupli_type,
			link_assets=self.link_assets,
			make_real=self.make_real,
			separate_swapped_faces=self.separate_swapped_faces
		)

		block_asset_cache: Dict[str, AssetProperties] = {}
		objects_to_delete = []

		context.window_manager.progress_begin(0, 100)
		total_objs = len(swap_source_objects)
		last_displayed_percent = -1
		last_printed_percent = -5

		# --- Run ---

		for idx, obj in enumerate(swap_source_objects):
			progress = idx / total_objs
			percent = int(progress * 100)

			if percent > last_displayed_percent:
				context.window_manager.progress_update(progress)
				last_displayed_percent = percent

			if percent >= last_printed_percent + 5:
				print(f"Progress: {percent}%")
				last_printed_percent = percent

			spawned_instances, should_delete = self._process_object(
				context, session, block_asset_cache, obj
			)
			total_swapped_instances += spawned_instances

			if should_delete:
				objects_to_delete.append(obj)

		# --- Cleanup/End ---

		delete_objects_batch(objects_to_delete)

		context.window_manager.progress_end()

		if total_swapped_instances == 0:
			self.report({'WARNING'}, "Nothing swapped")
			if not exclude_col.objects:
				bpy.data.collections.remove(exclude_col)
		else:
			self.report({'INFO'}, f"Total Blocks Swapped: {total_swapped_instances}")

		session.clear()
		block_asset_cache.clear()

		print(f"MeshSwap completed in {time.perf_counter() - t0:.2f} seconds")
		return {'FINISHED'}

	def _process_object(
		self,
		context: Context,
		session: SwapSession,
		block_asset_cache: Dict[str, AssetProperties],
		obj: Object,
	) -> Tuple[int, bool]:
		spawned_count = 0

		clean_mesh_geometry(obj)
		pre_processed_mats = prepare_materials(obj.data)
		mapper = build_grid_mapper(obj, pre_processed_mats)
		if mapper is None:
			return 0, False

		# -- Geometry Scan --
		processed_faces = scan_object_faces(obj, session, mapper, pre_processed_mats)
		if not processed_faces:
			return 0, False

		# COORDINATE MERGING
		threshold = max(
			cfg.BLOCK_SPATIAL_OVERRIDES.get(face.material.mat_block_id, cfg.DEFAULT_SPATIAL_VALUES)[1] * mapper.scale
			for face in processed_faces)

		print_debug_json(mapper, debug=-10, matrix_as_srt=True)
		debug_log(-10, f"Merge Threshold: {threshold}")

		print_debug_json(processed_faces, debug=-20)

		placements = merge_coordinates(processed_faces, obj, mapper, threshold)
		placements = handle_special_blocks(placements)

		print_debug_json(placements, debug=-30)

		# -- Candidate Decision/Resolution --
		resolved_placements, faces_to_delete = resolve_candidates(session, placements)
		if not resolved_placements:
			return 0, False

		print_debug_json(resolved_placements, debug=-40)

		# -- Filter Blocks --
		filter_double_blocks(resolved_placements, faces_to_delete)
		apply_custom_culling(resolved_placements, faces_to_delete, session, block_asset_cache)

		print_debug_json(resolved_placements, debug=-45)

		# -- PROCESS PLACEMENTS --
		for block_name, block_placements in resolved_placements.items():
			result = None
			if block_name not in block_asset_cache:
				result = checkExternal(session, block_name)
				if not result:
					continue
				block_asset_cache[block_name] = result

			asset_props = block_asset_cache.get(block_name)
			if not asset_props:
				continue

			if asset_props.direction_capable is None:
				obj_to_analyze = get_first_mesh(asset_props)
				analyze_asset_capabilities(obj_to_analyze, asset_props)

			print_debug_json(asset_props, debug=-50)

			is_rail = "rail" in block_name.lower().split("_")

			instance_configs: List[InstanceSpawnConfig] = []
			for placement in block_placements:
				faces = placement.faces
				custom_scale = (
					Vector((mapper.scale, faces[0].poly_area * mapper.scale, mapper.scale))
					if is_rail
					else Vector((mapper.scale, mapper.scale, mapper.scale))
				)
				instance_configs.append(
					InstanceSpawnConfig(
						world_location=Vector(placement.location),
						euler_rotation=calculate_block_transform(faces, asset_props, mapper.grid_to_world),
						scale=custom_scale,
					)
				)

			# -- Spawn Instances --
			spawned_count += add_instances_with_transforms(
				session,
				context,
				obj,
				asset_props,
				instance_configs,
				mapper.grid_to_world,
			)

		# -- Object Cleanup --
		if spawned_count == 0:
			return 0, False

		should_delete_obj = len(faces_to_delete) >= len(obj.data.polygons)

		if session.separate_swapped_faces:
			if should_delete_obj:
				# set_noswap_flag(obj) # NOTE: Ask other developers if should set noswap flag on user object
				obj.name = f"{obj.name}_swapped"
				return spawned_count, False

			separated_obj = duplicate_object(obj, duplicate_data=True)
			separated_obj.name = f"{obj.name}_swapped"
			for coll in obj.users_collection:
				coll.objects.link(separated_obj)

			set_noswap_flag(separated_obj)

			# Keep swapped faces on separated object
			all_indices = set(range(len(separated_obj.data.polygons)))
			unswapped_faces = all_indices - faces_to_delete
			delete_faces_batch(separated_obj, list(unswapped_faces))
			# Keep unswapped faces on original object

		if not should_delete_obj:
			delete_faces_batch(obj, list(faces_to_delete))

		return spawned_count, should_delete_obj


# =============================================================================
# REGISTRATION
# =============================================================================

classes = (
	MCPREP_OT_meshswap_path_reset,
	MCPREP_OT_meshswap_spawner,
	MCPREP_OT_reload_meshswap,
	MCPREP_OT_meshswap
)

def register():
	for cls in classes:
		bpy.utils.register_class(cls)
	external_asset_index.clear()

def unregister():
	for cls in reversed(classes):
		bpy.utils.unregister_class(cls)
	external_asset_index.clear()
