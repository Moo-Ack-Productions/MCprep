from typing import List, Optional, Tuple

from bpy.types import Mesh, MeshPolygon, MeshUVLoopLayer, Object
from mathutils import Matrix, Vector

from ...materials import generate
from . import meshswap_config as cfg
from .blender_utils import normalize_material_names
from .handlers import SPECIAL_HANDLERS, get_special_type, handle_standard
from .math_utils import (
	get_rot_matrix,
	get_uv_vectors,
)
from .models import (
	FaceGeometry,
	FaceStruct,
	GridSpaceMapper,
	MaterialNameContext,
	PreProcessedMaterial,
	ScanData,
	SwapSession,
)

# =============================================================================
# MATERIAL & POLYGON SCANNING
# =============================================================================

# --- Material ---
def _extract_material_direction(mat_base: str) -> Tuple[Optional[str], Optional[cfg.MaterialDirection]]:
	"""Extracts the matching directional suffix and MaterialDirection category from a base material name."""
	for direction in cfg.MaterialDirection:
		for suffix in direction.suffixes:
			if suffix in mat_base:
				return suffix, direction
	return None, None


def prepare_materials(mesh: Mesh) -> List[Optional[PreProcessedMaterial]]:
	"""Pre-processes mesh materials and maps them to their respective handlers."""
	pre_processed_mats: List[Optional[PreProcessedMaterial]] = []
	for mat in mesh.materials:
		if not mat:
			pre_processed_mats.append(None)
			continue

		mat_raw, mat_base, mat_block_id = normalize_material_names(mat.name)
		direction_suffix, direction_type = _extract_material_direction(mat_base)
		spec_type = get_special_type(mat_block_id)
		handler = SPECIAL_HANDLERS.get(spec_type, handle_standard)

		pre_processed_mats.append(PreProcessedMaterial(
			material=MaterialNameContext(
				mat_raw=mat_raw,
				mat_base=mat_base,
				mat_block_id=mat_block_id,
				direction_suffix=direction_suffix,
				direction_type=direction_type,
			),
			spec_type=spec_type,
			handler=handler,
		))
	return pre_processed_mats


# --- Poly ---
def _process_polygon(
	poly: MeshPolygon,
	mesh: Mesh,
	obj: Object,
	world_matrix: Matrix,
	world_matrix_3x3: Matrix,
	mapper: GridSpaceMapper,
	uv_layer: Optional[MeshUVLoopLayer],
	pre_processed_mats: List[Optional[PreProcessedMaterial]],
	session: SwapSession,
) -> Optional[FaceStruct]:
	"""Processes an individual polygon face, runs handlers, and returns a FaceStruct."""
	if poly.material_index < 0 or poly.material_index >= len(pre_processed_mats):
		return None

	processed_mat = pre_processed_mats[poly.material_index]
	if not processed_mat:
		return None

	mat_context = processed_mat.material

	is_ignored = (
		mat_context.mat_block_id in cfg.SKIPPED_BLOCK_IDS
		or mat_context.mat_base in cfg.SKIPPED_MAT_BASES
	)

	uv_u_tangent, uv_v_bitangent = (
		get_uv_vectors(obj, mesh.vertices, world_matrix, poly, uv_layer)
		if uv_layer else (None, None)
	)

	world_pos = world_matrix @ poly.center
	world_normal = (world_matrix_3x3 @ poly.normal).normalized()

	geometry = FaceGeometry(
		world_pos=world_pos,
		world_normal=world_normal,
		grid_pos=mapper.local_to_grid_pos(poly.center),
		grid_normal=mapper.world_to_grid_normal(world_normal),
		uv_u_tangent=uv_u_tangent,
		uv_v_bitangent=uv_v_bitangent
	)

	# Context payload for handlers
	scan_data = ScanData(
		material=mat_context,
		geometry=geometry,
		mapper=mapper,
		poly=poly,
		mesh_vertices=mesh.vertices,
		uv_layer=uv_layer,
		uv_vectors=(uv_u_tangent, uv_v_bitangent),
		obj=obj,
		exporter=session.exporter
	)

	# Execute handler logic
	if not is_ignored:
		result = processed_mat.handler(scan_data)
		if not result:
			is_ignored = True
			result = handle_standard(scan_data)
	else:
		# Faces marked for deletion (is_ignored), fallback to standard handler
		# so faces are grouped to the correct grid cell
		result = handle_standard(scan_data)

	if not result:
		return None

	target_world_pos = (
		Vector(result.position)
		if result.is_decoupled
		else mapper.grid_to_world_pos(result.position)
	)
	canon_name, _ = generate.get_mc_canonical_name(mat_context.mat_base)

	# Create a per-face MaterialNameContext so handler overrides do not mutate shared PreProcessedMaterial entries
	final_mat_context = MaterialNameContext(
		mat_raw=mat_context.mat_raw,
		mat_base=mat_context.mat_base,
		mat_block_id=mat_context.mat_block_id,
		direction_suffix=mat_context.direction_suffix,
		direction_type=result.direction_override or mat_context.direction_type,
	)

	return FaceStruct(
		material=final_mat_context,
		geometry=geometry,
		grid_coord=result.position,
		target_world_pos=target_world_pos,
		custom_rotation=result.rotation,
		is_decoupled=result.is_decoupled,
		nudge_offset=result.nudge_offset,
		poly_index=poly.index,
		poly_area=poly.area,
		special_type=processed_mat.spec_type,
		canonical_name=canon_name,
		is_ignored=is_ignored
	)


def scan_object_faces(
	obj: Object,
	session: SwapSession,
	mapper: GridSpaceMapper,
	pre_processed_mats: List[Optional[PreProcessedMaterial]],
) -> Optional[List[FaceStruct]]:
	"""
	Processes individual polygon faces and returns a list of FaceStruct for each polygon.

	Args:
		obj: The Blender mesh object to scan.
		session: The active swap session configuration and cache container.
		mapper: The calculated GridSpaceMapper
		pre_processed_mats: List of Pre-Processed-Materials

	Returns:
		List of processed FaceStruct faces,
		or None if no valid faces were processed.
	"""
	# Initialization & Context Setup
	mesh = obj.data
	world_matrix = obj.matrix_world
	world_matrix_3x3 = get_rot_matrix(world_matrix)

	active_uv = mesh.uv_layers.active
	uv_layer = getattr(active_uv, "data", active_uv) if active_uv else None

	processed_faces: List[FaceStruct] = []
	for poly in mesh.polygons:
		face_struct = _process_polygon(
			poly, mesh, obj, world_matrix, world_matrix_3x3,
			mapper, uv_layer, pre_processed_mats, session
		)
		if face_struct:
			processed_faces.append(face_struct)

	if not processed_faces:
		return None

	return processed_faces

