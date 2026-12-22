
import math
from typing import List, Optional

from bpy.types import Object
from mathutils import Euler, Matrix

from . import meshswap_config as cfg
from .blender_utils import (
	get_collection_roots,
	normalize_material_names,
)
from .debug import debug_log
from .math_utils import VEC_DOWN_Y, VEC_UP_Z, build_orthonormal_basis
from .meshswap_config import MaterialDirection, SpecialBlockType
from .models import (
	AssetProperties,
	AssetSourceType,
	FaceStruct,
)

# =============================================================================
# STATIC MATH
# =============================================================================

ROT_90_Z = Matrix.Rotation(math.pi / 2, 3, "Z")


# =============================================================================
# ASSET CAPABILITY ANALYSIS
# =============================================================================

def get_first_mesh(asset_prop: AssetProperties) -> Optional[Object]:
	"""
	Returns the first mesh object to analyze capabilities from asset_props,
	handling objects, collections, and armature assets.
	"""
	if asset_prop.object:
		return asset_prop.object

	if asset_prop.asset_type != AssetSourceType.COLLECTION:
		return None

	current_level = get_collection_roots(asset_prop.collection)
	coll_objs = set(asset_prop.collection.all_objects)

	while current_level:
		next_level = []

		for obj in current_level:
			if obj.type == "MESH":
				return obj

			# If not a mesh, gather its children for the next depth level check
			next_level.extend([child for child in obj.children if child in coll_objs])

		current_level = next_level

	return None


def analyze_asset_capabilities(obj: Optional[Object], asset_prop: AssetProperties) -> None:
	"""
	Scans the given asset's materials and custom properties to set
	directional capability flags. Factors in user-defined material overrides.
	"""
	if not obj:
		asset_prop.direction_capable = False
		asset_prop.imp_has_front = False
		asset_prop.imp_has_back = False
		asset_prop.imp_has_top = False
		asset_prop.imp_has_bottom = False
		asset_prop.imp_has_side = False
		return

	is_directional = False

	mat_names = {
		normalize_material_names(slot.material.name)[1] for slot in obj.material_slots if slot and slot.material
	}

	_, _, clean_name = normalize_material_names(obj.name)

	for direction in MaterialDirection:
		has_override = getattr(asset_prop, direction.override_prop, None) is not None

		# An explicit material override guarantees the capability
		if has_override:
			setattr(asset_prop, direction.capability_prop, True)
			is_directional = True
		else:
			has_suffix = any(suffix in mn for mn in mat_names for suffix in direction.suffixes)
			setattr(asset_prop, direction.capability_prop, has_suffix)
			if direction.value != 'side' and has_suffix:  # imp_has_side is intentionally left out
				is_directional = True

	if not is_directional:
		is_directional = obj.get("is_directional", any(x in clean_name for x in cfg.IS_DIRECTIONAL))

	asset_prop.direction_capable = is_directional


# =============================================================================
# BLOCK ORIENTATION SOLVER
# =============================================================================

def calculate_block_transform(faces: List[FaceStruct], asset_prop: AssetProperties, grid_to_world: Matrix) -> Euler:
	"""Calculates the World Space orientation for a block instance by analyzing face normals and UVs"""
	debug_level = -51

	for face in faces:
		if face.custom_rotation:
			return face.custom_rotation

	# CATEGORIZE FACES
	is_door = any(face.special_type == SpecialBlockType.DOOR for face in faces)

	def find_best_face(
		direction: MaterialDirection,
		has_direction: bool = True,
		allow_door_fallback: bool = False,
	) -> Optional[FaceStruct]:
		"""Get relevant face based on its MaterialDirection."""
		if not has_direction and not is_door:
			return None

		matches = [face for face in faces if face.material.direction_type is direction]
		if not matches and allow_door_fallback:
			matches = faces
		if not matches:
			return None

		# Prefer faces oriented toward +X/+Y/+Z as a deterministic tie-breaker on symmetric faces
		# (0.01 threshold for floating point errors)
		outward_faces = [f for f in matches if max(f.geometry.world_normal) > 0.01]

		return outward_faces[0] if outward_faces else matches[0]

	front_face = find_best_face(
		MaterialDirection.FRONT,
		asset_prop.imp_has_front,
		allow_door_fallback=is_door and any(f.material.direction_suffix == "_bottom" for f in faces),
	)
	back_face = find_best_face(MaterialDirection.BACK, asset_prop.imp_has_back)
	top_face = find_best_face(MaterialDirection.TOP, asset_prop.imp_has_top)
	bottom_face = find_best_face(MaterialDirection.BOTTOM, asset_prop.imp_has_bottom)
	side_face = find_best_face(MaterialDirection.SIDE, asset_prop.imp_has_side)

	def get_vec(face, attr, invert=False):
		"""Gets oriented vector from face structs."""
		if not face:
			return None
		vec = getattr(face.geometry, attr)
		return -vec if invert else vec

	is_west_side = bool(side_face and side_face.material.direction_suffix == "_west")

	# Determine Forward/Up Vector
	forward = (
		get_vec(front_face, "world_normal")
		or get_vec(back_face, "world_normal", invert=True)
		or get_vec(top_face, "uv_v_bitangent", invert=True)
		or get_vec(bottom_face, "uv_v_bitangent")
		or get_vec(side_face, "uv_u_tangent", invert=is_west_side)
		or (grid_to_world @ VEC_DOWN_Y)
	).normalized()

	up = (
		get_vec(front_face, "uv_v_bitangent")
		or get_vec(back_face, "uv_v_bitangent")
		or get_vec(bottom_face, "world_normal", invert=True)
		or get_vec(side_face, "uv_v_bitangent")
		or get_vec(top_face, "world_normal")
		or (grid_to_world @ VEC_UP_Z)
	).normalized()

	# Orthogonalize the forward and up vectors to ensure a valid rotation matrix
	x_axis, y_axis, z_axis = build_orthonormal_basis(forward, up, grid_to_world, debug_level=debug_level)

	# DOOR HINGE LOGIC
	# Check the 'U' tangent of the front face to see if hinge should be on left or right side
	if (
		is_door
		and front_face
		and front_face.geometry.uv_u_tangent is not None
		and front_face.geometry.uv_u_tangent.dot(x_axis) >= 0
	):
		x_axis, y_axis = -x_axis, z_axis.cross(-x_axis).normalized()

	rotation_matrix = Matrix((x_axis, y_axis, z_axis)).transposed()

	# REFINEMENT
	# Rotate asset until front face points in an unclaimed direction
	if asset_prop.imp_has_front and not front_face:
		claimed_normals = [face.geometry.world_normal for face in faces]
		native_front = VEC_DOWN_Y

		for i in range(4):
			world_front = rotation_matrix @ native_front
			# Dot > 0.9 indicates roughly parallel alignment with an existing normal
			if any(world_front.dot(norm) > 0.9 for norm in claimed_normals):
				rotation_matrix @= ROT_90_Z
				continue

			debug_log(debug_level, f"Valid rotation found at {i * 90} degrees.")
			break

	return rotation_matrix.to_euler()
