from dataclasses import dataclass
from typing import List, Optional, Tuple

import bpy
from bpy.types import Collection, Context, Object
from mathutils import Euler, Matrix, Vector

from . import meshswap_config as cfg
from .blender_utils import (
	create_collection_instance,
	duplicate_object,
	get_or_create_collection,
	set_noswap_flag,
	spawn_make_real,
)
from .math_utils import get_transform_matrix, scale_vector
from .models import (
	AssetProperties,
	AssetSourceType,
	InstanceSpawnConfig,
	SwapSession,
)

# =============================================================================
# DATACLASS
# =============================================================================

@dataclass
class FinalizedInstanceTransform:
	"""Stores the pre-calculated, finalized transformation data for a spawned instance."""

	location: Vector
	rotation_euler: Euler
	scale: Vector
	rotation_matrix: Matrix


# =============================================================================
# TRANSFORM FINALIZATION
# =============================================================================

def _compute_processed_instances(
	source_obj: Object,
	asset_prop: AssetProperties,
	instance_configs: List[InstanceSpawnConfig],
	grid_to_world: Optional[Matrix],
	exporter_used: str,
) -> List[FinalizedInstanceTransform]:
	"""Precomputes global matrices and exporter-specific offsets for block placements."""
	processed_instances = []

	# Pre-resolve Exporter-specific coordinate fixes
	# jMC2Obj and Mineways use slightly different block geometry models for certain blocks
	exporter_specfic_offset = None
	if exporter_used == "jmc2obj":
		asset_name = asset_prop.importName
		for key, (match_type, offset) in cfg.JMC2OBJ_OFFSETS.items():
			is_match = (match_type is cfg.MatchType.PARTIAL and key in asset_name) or (
				match_type is cfg.MatchType.EXACT and key == asset_name
			)
			if is_match:
				exporter_specfic_offset = Vector(offset)
				break

	fallback_euler = grid_to_world.to_euler() if (grid_to_world and not asset_prop.direction_capable) else None

	for config in instance_configs:
		rotation = fallback_euler if fallback_euler else (config.euler_rotation or source_obj.rotation_euler)

		# Need to convert 3x3 Euler rotation matrix into a 4x4 matrix so it can accept the location transforms below
		rot_matrix = get_transform_matrix(rotation.to_matrix())
		location = config.world_location.copy()
		grid_oriented_matrix = rot_matrix.copy()

		# Apply Local Space offset (asset-local origin offset).
		# So the asset's pivot origin aligns with the target World Space spawn location,
		# if the asset has a diffrent pivot point (ex. door hinge)
		if asset_prop.placement_offset.length_squared > 0:
			scaled_offset = scale_vector(asset_prop.placement_offset, config.scale)
			location -= grid_oriented_matrix @ scaled_offset

		if exporter_specfic_offset:
			scaled_exporter_offset = scale_vector(exporter_specfic_offset, config.scale)
			location += grid_oriented_matrix @ scaled_exporter_offset

		# Apply Local Space rotation offset
		# (Rotates the asset relative to Grid orientation, does not effect location placement)
		has_rot_offset = any(abs(v) > 1e-5 for v in asset_prop.rotation_offset)
		if has_rot_offset:
			rot_matrix = grid_oriented_matrix @ asset_prop.rotation_offset.to_matrix().to_4x4()
			rotation = rot_matrix.to_euler()

		processed_instances.append(
			FinalizedInstanceTransform(
				location=location, rotation_euler=rotation, scale=config.scale, rotation_matrix=rot_matrix
			)
		)

	return processed_instances


# =============================================================================
# INSTANCING / SPAWNING TYPE
# =============================================================================

# --- DUPLIVERT INSTANCING ---
def _create_swap_proxy(asset_prop: AssetProperties, target_coll: Collection) -> Object:
	"""Instantiates a proxy object used for duplivert instancing."""
	if asset_prop.asset_type == AssetSourceType.COLLECTION:
		proxy = create_collection_instance(
			instance_name=f"proxy_{asset_prop.importName}",
			source_coll=asset_prop.collection,
			move_to_col=target_coll,
		)
	else:
		proxy = duplicate_object(asset_prop.object)
		proxy.name = f"proxy_{asset_prop.object.name}"
		asset_prop.strip_custom_properties(proxy)
		target_coll.objects.link(proxy)
	return proxy


def _spawn_dupliverts_instances(
	asset_prop: AssetProperties,
	instances: List[FinalizedInstanceTransform],
	target_col: Collection,
	dupli_type: str,
	grid_to_world: Optional[Matrix],
) -> None:
	"""Generates an instancer point/face cloud mesh and parents a proxy asset to it."""
	mesh = bpy.data.meshes.new(name=f"MS_Points_{asset_prop.importName}")
	instancer_obj = bpy.data.objects.new(f"MS_Dupli_{asset_prop.importName}", mesh)
	target_col.objects.link(instancer_obj)
	set_noswap_flag(instancer_obj)

	do_face_instancing = (dupli_type == 'FACES') and bool(asset_prop.direction_capable)
	verts: List[Vector] = []
	faces: List[Tuple[int, int, int, int]] = []

	if not do_face_instancing:
		# - Vertex Instancing (Position only, no rotation support)
		verts = [inst.location for inst in instances]
	else:
		# - Face Instancing (Orientation/Rotation)
		for inst in instances:
			idx = len(verts)
			verts.extend(
				[
					(inst.rotation_matrix @ quad_vert) + inst.location
					for quad_vert in cfg.PROXY_QUAD_VERTS
				]
			)
			faces.append((idx, idx + 1, idx + 2, idx + 3))

	mesh.from_pydata(verts, [], faces)
	mesh.update()

	instancer_obj.instance_type = 'FACES' if do_face_instancing else 'VERTS'
	instancer_obj.show_instancer_for_viewport = False
	instancer_obj.show_instancer_for_render = False

	proxy_obj = _create_swap_proxy(asset_prop, target_col)

	if do_face_instancing:
		instancer_obj.use_instance_faces_scale = False
	else:
		proxy_obj.rotation_euler = (
			grid_to_world.to_euler()
			if grid_to_world
			else instances[0].rotation_euler
		)

	proxy_obj.scale = instances[0].scale
	proxy_obj.parent = instancer_obj


# --- STANDARD OBJECT & COLLECTION SPAWNING ---
def _spawn_standard_instances(
	asset_prop: AssetProperties,
	instances: List[FinalizedInstanceTransform],
	target_col: Collection,
	make_real: bool,
	join_meshes: bool,
) -> List[Object]:
	"""Spawns individual mesh objects or collection instances into the scene."""
	created_objects: List[Object] = []

	if make_real:
		for inst in instances:
			spawned_real = spawn_make_real(
				asset_prop, target_col, inst.location, inst.rotation_matrix
			)
			for obj in spawned_real:
				if not obj.parent:
					obj.scale = inst.scale
			created_objects.extend(spawned_real)
		return created_objects

	# Standard Spawn (Individual Objects)
	for inst in instances:
		if asset_prop.asset_type == AssetSourceType.COLLECTION:
			new_obj = create_collection_instance(
				instance_name=asset_prop.importName,
				source_coll=asset_prop.collection,
				move_to_col=target_col,
				loc=inst.location,
				rot=inst.rotation_euler
			)
		else:
			new_obj = duplicate_object(
				asset_prop.object,
				duplicate_data=join_meshes,
				loc=inst.location,
				rot=inst.rotation_euler,
			)
			asset_prop.strip_custom_properties(new_obj)
			target_col.objects.link(new_obj)

		new_obj.scale = inst.scale
		created_objects.append(new_obj)

	return created_objects


# =============================================================================
# INSTANCE SPAWN ENTRY POINT
# =============================================================================

def add_instances_with_transforms(
	session: SwapSession,
	context: Context,
	source_obj: Object,
	asset_prop: AssetProperties,
	instance_configs: List[InstanceSpawnConfig],
	grid_to_world: Optional[Matrix] = None,
) -> int:
	"""
	Spawns replacement assets using the selected instancing method, make real, or traditional join meshes.

	Returns:
		The number of successfully spawned instances.
	"""
	target_col = get_or_create_collection("Swapped Blocks", context.collection)

	instances = _compute_processed_instances(
		source_obj, asset_prop, instance_configs, grid_to_world, session.exporter
	)

	if session.use_dupliverts:
		_spawn_dupliverts_instances(
			asset_prop, instances, target_col, session.dupli_type, grid_to_world
		)
		return len(instances)

	join_meshes = session.meshswap_join
	use_make_real = session.make_real and not (join_meshes or session.link_assets)

	created_objects = _spawn_standard_instances(
		asset_prop, instances, target_col, use_make_real, join_meshes
	)

	if join_meshes and len(created_objects) > 1 and asset_prop.asset_type == AssetSourceType.OBJECT:
		mesh_objs = [obj for obj in created_objects if obj.type == 'MESH']
		if len(mesh_objs) > 1:
			bpy.ops.object.select_all(action='DESELECT')
			for obj in mesh_objs:
				obj.select_set(True)
			context.view_layer.objects.active = mesh_objs[0]

			bpy.ops.object.join()
			context.active_object.name = f"Joined_{asset_prop.importName}"

	return len(instances)
