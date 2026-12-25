import contextlib
from typing import Dict, List, Optional, Set, Tuple, Union

import bmesh
import bpy
import numpy as np
from bpy.types import Collection, Context, Object, Struct
from mathutils import Euler, Matrix, Vector

from ...commonmcobj_parser import CommonMCOBJTextureType
from . import meshswap_config as cfg
from .models import AssetProperties, AssetSourceType

# =============================================================================
# COLLECTION MANAGEMENT
# =============================================================================

def get_or_create_collection(col_name: str, parent_col: Optional[Collection]) -> Collection:
	"""
	Return an MCprep-owned collection, creating it when necessary.

	Collections are identified by the `MCprep_collection_id` custom property
	rather than by name alone, so user-created collections with matching names
	are not used accidentally.

	Args:
		col_name: The name of the collection to retrieve or create.
		parent_col: Optional parent collection to link to. If None, the newly
			created collection stays unlinked from the scene (hidden by default).
	Returns:
		Collection: The retrieved or newly created Blender Collection.
	"""

	target_col = next((col for col in bpy.data.collections if col.get("MCprep_collection_id") == col_name),None)

	if target_col:
		return target_col

	# If not found, create a new collection
	new_col = bpy.data.collections.new(col_name)
	new_col["MCprep_collection_id"] = col_name  # Apply MCprep ownership tag
	if parent_col:
		parent_col.children.link(new_col)
	else:
		new_col.use_fake_user = True

	return new_col


def get_exclude_collection(context: Context) -> Collection:
	"""
	Retrieves or creates the hidden exclusion collection used
	to store imported source library assets and hides it across
	all view layers.
	"""
	col = get_or_create_collection(cfg.EXCLUDE_COL_NAME, context.scene.collection)

	for view_layer in context.scene.view_layers:
		layer_exclude_col = view_layer.layer_collection.children.get(col.name)
		if layer_exclude_col:
			layer_exclude_col.exclude = True

	return col


def get_collection_roots(coll: Collection, allowed_types: Optional[Set[str]] = None) -> List[Object]:
	"""
	Returns the relative root objects within a Blender collection.

	Relative root objects are defined as those whose parent is either None
	or the object's parent is not linked to the same collection.

	Args:
		coll: The Blender collection to search.
		allowed_types: An optional set of Blender object type strings
			(e.g. `{'MESH', 'EMPTY'}`) to filter results. If None, all types are included.
	Returns:
		List of filtered root Blender objects.
	"""
	coll_objs = set(coll.objects)

	if allowed_types is None:
		return [obj for obj in coll_objs if obj.parent not in coll_objs]

	return [
		obj for obj in coll_objs
		if obj.type in allowed_types and obj.parent not in coll_objs
	]


def get_collection_center(coll: Collection, allowed_types: Optional[Set[str]] = None) -> Vector:
	"""Averages the locations of a collection's root objects to find its center."""
	roots = get_collection_roots(coll, allowed_types=allowed_types)
	if not roots:
		return Vector((0.0, 0.0, 0.0))

	center = sum((obj.location for obj in roots), Vector())
	return center / len(roots)


def get_collection_hierarchy(coll: Collection, allowed_types: Optional[Set[str]] = None) -> List[Object]:
	"""
	Returns objects within a collection in breadth-first hierarchy order
	(root objects first, then children, then grandchildren), sorted by name per level.
	"""
	results: List[Object] = []
	current_level = sorted(get_collection_roots(coll), key=lambda o: o.name)
	coll_objs = set(coll.all_objects)

	while current_level:
		next_level: List[Object] = []

		for obj in current_level:
			if allowed_types is None or obj.type in allowed_types:
				results.append(obj)

			next_level.extend(child for child in obj.children if child in coll_objs)

		next_level.sort(key=lambda o: o.name)
		current_level = next_level

	return results


def reset_collection_root_location(coll: Collection) -> None:
	"""Resets the collection's instance offset and shifts root objects so their shared center sits at (0, 0, 0)."""
	if hasattr(coll, "instance_offset"):
		coll.instance_offset = (0.0, 0.0, 0.0)

	allowed_types = {'MESH', 'EMPTY', 'ARMATURE'}
	root_objects = get_collection_roots(coll, allowed_types=allowed_types)
	if not root_objects:
		return

	center = get_collection_center(coll, allowed_types=allowed_types)
	if center.length_squared > 0:
		for obj in root_objects:
			obj.location -= center


# =============================================================================
# OBJECT DUPLICATION & HIERARCHY SPAWNING
# =============================================================================

def duplicate_object(
		obj: Object,
		duplicate_data: bool = False,
		loc: Optional[Vector] = None,
		rot: Optional[Euler] = None
)-> Object:
	"""
	Duplicates an object, optionally creating an independent data block.

	Args:
		obj: The Blender object to duplicate.
		duplicate_data: If True, creates an independent copy of the mesh data block.
		loc: Optional location placement.
		rot: Optional rotation (Euler) placement.
	Returns:
		The newly duplicated object.
	"""
	duplicate_obj = obj.copy()

	if duplicate_data and duplicate_obj.data:
		duplicate_obj.data = duplicate_obj.data.copy()

	if loc is not None:
		duplicate_obj.location = loc
	if rot is not None:
		duplicate_obj.rotation_euler = rot

	return duplicate_obj


def create_collection_instance(
		instance_name: str,
		source_coll: Collection,
		move_to_col: Collection,
		loc: Optional[Vector] = None,
		rot: Optional[Euler] = None
) -> Object:
	"""Creates a linked instance of a collection.

	Args:
		instance_name: Name for the new instance object.
		source_coll: The collection to instance.
		move_to_col: The collection to link the new instance into.
		loc: Optional world location for the instance.
		rot: Optional rotation (Euler) for the instance.

	Returns:
		The newly created instance object.
	"""
	instance_obj = bpy.data.objects.new(instance_name, None)
	instance_obj.instance_type = 'COLLECTION'
	instance_obj.instance_collection = source_coll

	if loc is not None:
		instance_obj.location = loc
	if rot is not None:
		instance_obj.rotation_euler = rot

	instance_obj.empty_display_size = 0.25
	move_to_col.objects.link(instance_obj)

	return instance_obj


def _remap_pointers(rna_struct: Struct, source_to_duplicate: Dict[Object, Object]) -> None:
	"""
	Remap object references inside RNA properties and nested collections to the newly duplicated objects.

	Changing some pointer properties can alter inverse/bind matrices, so preserve
	those matrices and restore them after all pointer targets have been updated.

	Args:
		rna_struct: The internal RNA property struct (Modifier, Constraint).
		source_to_duplicate: Dictionary mapping original source objects to their new duplicates [Key: Original -> Value: Duplicate].
	"""
	mat_inv_backup = getattr(rna_struct, "matrix_inverse", None)
	inv_mat_backup = getattr(rna_struct, "inverse_matrix", None)

	if mat_inv_backup is not None:
		mat_inv_backup = Matrix(mat_inv_backup)
	if inv_mat_backup is not None:
		inv_mat_backup = Matrix(inv_mat_backup)

	for prop in rna_struct.bl_rna.properties:
		if prop.type == 'POINTER' and not prop.is_readonly:
			val = getattr(rna_struct, prop.identifier)

			if isinstance(val, Object) and val in source_to_duplicate:
				setattr(rna_struct, prop.identifier, source_to_duplicate[val])

		elif prop.type == 'COLLECTION':
			# Some properties store additional object targets in nested RNA collections.
			for item in getattr(rna_struct, prop.identifier):
				if hasattr(item, "bl_rna"):
					_remap_pointers(item, source_to_duplicate)

	# Restore bind matrices
	if mat_inv_backup is not None:
		rna_struct.matrix_inverse = mat_inv_backup
	if inv_mat_backup is not None:
		rna_struct.inverse_matrix = inv_mat_backup


def _remap_drivers(duplicate_obj: Object, source_to_duplicate: Dict[Object, Object]) -> None:
	"""
	Remap driver targets across the object, data, and shape keys.

	Args:
		duplicate_obj: The duplicated object to remap drivers for.
		source_to_duplicate: Dictionary mapping original source objects to their new duplicates [Key: Original -> Value: Duplicate].
	"""
	shape_keys = getattr(duplicate_obj.data, "shape_keys", None)
	data_blocks = (duplicate_obj, duplicate_obj.data, shape_keys)

	for block in data_blocks:
		if block is None:
			continue

		anim_data = getattr(block, "animation_data", None)
		if not anim_data or not anim_data.drivers:
			continue

		for fcurve in anim_data.drivers:
			for var in fcurve.driver.variables:
				for target in var.targets:
					if isinstance(target.id, Object) and target.id in source_to_duplicate:
						target.id = source_to_duplicate[target.id]


def _remap_object_references(duplicate_obj: Object, source_to_duplicate: Dict[Object, Object]) -> None:
	"""Remap object references across modifiers, constraints, custom properties, and drivers."""

	for rna_struct in (*duplicate_obj.modifiers, *duplicate_obj.constraints):
		_remap_pointers(rna_struct, source_to_duplicate)

	# Remap object references in custom properties
	for key, val in duplicate_obj.items():
		if isinstance(val, Object) and val in source_to_duplicate:
			duplicate_obj[key] = source_to_duplicate[val]

	_remap_drivers(duplicate_obj, source_to_duplicate)


def spawn_make_real(asset_prop: AssetProperties, target_col: Collection, loc: Vector, rot_mat: Matrix) -> List[Object]:
	"""Spawns an asset as fully independent 'real' geometry, duplicating hierarchies if it's a collection."""

	# Single Object Swap
	if asset_prop.asset_type == AssetSourceType.OBJECT:
		duplicate_obj = duplicate_object(asset_prop.object, duplicate_data=True, loc=loc, rot=rot_mat.to_euler())
		asset_prop.strip_custom_properties(duplicate_obj)
		target_col.objects.link(duplicate_obj)

		return [duplicate_obj]

	# Collection Swap
	transform_mat = Matrix.Translation(loc) @ rot_mat

	# Create duplicates and establish original -> duplicate mapping
	# Key: Original obj -> Value: Duplicated obj
	source_to_duplicate: Dict[Object, Object] = {
		obj: duplicate_object(obj, duplicate_data=True)
		for obj in asset_prop.collection.objects
	}

	spawned_objects = list(source_to_duplicate.values())

	# Link duplicates and strip custom properties
	for duplicate_obj in spawned_objects:
		asset_prop.strip_custom_properties(duplicate_obj)
		target_col.objects.link(duplicate_obj)

	# Re-establish parent hierarchies
	for source_obj, duplicate_obj in source_to_duplicate.items():
		dup_parent = source_to_duplicate.get(source_obj.parent)

		if dup_parent is not None:
			duplicate_obj.parent = dup_parent
			duplicate_obj.matrix_parent_inverse = source_obj.matrix_parent_inverse.copy()

	# Apply transformations and remap internal references
	# NOTE: The complete hierarchy must be established before setting matrix_world
	# to avoid placement bug.
	for source_obj, duplicate_obj in source_to_duplicate.items():

		if source_obj.parent not in source_to_duplicate:
			duplicate_obj.matrix_world = transform_mat

		_remap_object_references(duplicate_obj, source_to_duplicate)

		duplicate_obj.update_tag()

	return spawned_objects


# =============================================================================
# SCENE SELECTION, FLAGS & VALIDATION
# =============================================================================

def prep_obj_list(context: Context) -> List[Object]:
	"""Filters object selection and return valid mesh objects for swapping."""
	return [
		obj for obj in context.selected_objects
		if obj.type == 'MESH'
		and not has_noswap_flag(obj)
		and not (obj.hide_get() or obj.hide_viewport or obj.hide_render)
		and obj.data.materials
		and obj.data.polygons
	]


def set_noswap_flag(target: Union[Object, Collection], state: bool = True) -> None:
	"""Applies the MCprep_noSwap flag to the object's data if possible, else the object/collection itself."""
	if hasattr(target, "data") and target.data:
		target.data["MCprep_noSwap"] = state
	else:
		target["MCprep_noSwap"] = state


def has_noswap_flag(target: Union[Object, Collection]) -> bool:
	"""Checks if the MCprep_noSwap flag exists on the object's data or the object/collection itself."""
	if hasattr(target, "data") and target.data:
		return bool(target.data.get("MCprep_noSwap"))
	return bool(target.get("MCprep_noSwap"))


def is_obj_atlas_export(obj: Object) -> bool:
	"""Check if the given object is meshswap tex compatible.

	Atlas textures are ones where all textures are combined into a single file,
	while individual textures is where there is one image file per block type.

	Returns a bool. If false, the UI will show a warning and link to doc
	about using the right settings.
	"""
	if not obj:
		# Don't trigger the UI warning
		return True

	# If the header exists then we should be fine
	if "MCPREP_OBJ_HEADER" in obj:
		if obj.get("MCPREP_OBJ_FILE_TYPE") == "ATLAS":
			return False
	elif "COMMONMCOBJ_HEADER" in obj and obj.get("PARENTED_EMPTY") is not None:
		tex = CommonMCOBJTextureType[obj["PARENTED_EMPTY"]["texture_type"]]
		if tex is CommonMCOBJTextureType.ATLAS:
			return False

	return True


# =============================================================================
# MESH & DATABLOCK CLEANUP
# ===========================================================================

def clean_mesh_geometry(obj: Object) -> None:
	"""Performs geometry cleanup by removing double vertices."""
	mesh = obj.data
	bm = bmesh.new()
	bm.from_mesh(mesh)
	if bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.0001):
		bm.to_mesh(mesh)
	bm.free()


def delete_faces_batch(obj: Object, face_indices: List[int]) -> None:
	"""Deletes list of processed faces from mesh object"""
	if not face_indices:
		return

	bm = bmesh.new()
	bm.from_mesh(obj.data)
	bm.faces.ensure_lookup_table()

	faces_to_remove = [bm.faces[i] for i in face_indices]

	if faces_to_remove:
		bmesh.ops.delete(bm, geom=faces_to_remove, context="FACES")
		bm.to_mesh(obj.data)
		obj.data.update()
	bm.free()


def delete_objects_batch(objects_to_delete: List[Object]) -> None:
	"""
	Delete a batch of objects and clean up any resulting orphaned
	data blocks (meshes, materials, images) that are no longer used.
	Safely handles invalid datablocks.
	"""
	if not objects_to_delete:
		return

	meshes_to_check = set()
	materials_to_check = set()
	images_to_check = set()

	# ReferenceError is suppressed in case a datablock was already freed or invalidated.

	with contextlib.suppress(ReferenceError):
		for obj in objects_to_delete:
			if not (obj.type == 'MESH' and obj.data):
				continue
			meshes_to_check.add(obj.data)

			for slot in getattr(obj, "material_slots", []):
				if not slot.material or slot.material.use_fake_user:
					continue
				materials_to_check.add(slot.material)

	# Object Removal
	with contextlib.suppress(ReferenceError):
		bpy.data.batch_remove(objects_to_delete)

	# Mesh Removal
	meshes_to_remove = [
		mesh for mesh in meshes_to_check
		if mesh.users == 0 and not mesh.use_fake_user]

	if meshes_to_remove:
		bpy.data.batch_remove(meshes_to_remove)

	# Material Removal
	materials_to_remove = [
		mat for mat in materials_to_check
		if mat.users == 0 and not mat.use_fake_user]

	for mat in materials_to_remove:
		if not (mat.use_nodes and mat.node_tree):
			continue
		for node in mat.node_tree.nodes:
			if not (node.type == 'TEX_IMAGE' and node.image is not None):
				continue
			img = node.image
			if img.use_fake_user:
				continue
			images_to_check.add(img)

	if materials_to_remove:
		bpy.data.batch_remove(materials_to_remove)

	# Image Removal
	images_to_remove = [
		img for img in images_to_check
		if img.users == 0 and not img.use_fake_user]

	if images_to_remove:
		bpy.data.batch_remove(images_to_remove)


# =============================================================================
# ASSET & MATERIAL STRING NORMALIZATION
# =============================================================================

def remove_prefix(text: str, prefix: str) -> str:
	"""Remove a leading prefix if present."""
	if text.startswith(prefix):
		return text[len(prefix) :]
	return text


def remove_suffix(text: str, suffix: str) -> str:
	"""Remove a trailing suffix if present."""
	if text.endswith(suffix):
		return text[: -len(suffix)]
	return text


def normalize_asset_name(raw_name: str) -> str:
	"""Standardizes asset names by stripping suffixes/prefixes, exporter tags, and duplication suffixes ('.001' extensions)."""
	clean_name = raw_name
	for prefix in cfg.ASSET_PREFIXES:
		clean_name = remove_prefix(clean_name, prefix)
	return cfg.RE_DOT_EXTENSION.sub('', clean_name)


def normalize_material_names(raw_name: str) -> Tuple[str, str, str]:
	"""
	Splits raw material name string into its base name and block ID.

	Args:
		Returns:
			raw_name, mat_base, mat_block_id
			- raw_name: `Leading/trailing` whitespace trimmed
			- mat_base: `.001` extensions and exporter prefixes stripped
			- mat_block_id: `mat_base` changes and directional suffixes stripped
	"""

	# Base name: Strip '.001' and exporter prefixes
	raw_name = raw_name.strip()
	mat_base = normalize_asset_name(raw_name.lower())

	# Block ID: Strip directional suffixes (top, side, left, etc.) to get the generalized block name
	mat_block_id = mat_base
	for suffix in cfg.SUFFIXES_TO_REMOVE:
		mat_block_id = mat_block_id.replace(suffix, '')

	return raw_name, mat_base, mat_block_id


# =============================================================================
# COORDINATE CALCULATIONS
# =============================================================================

def compute_asset_local_bounds(
	asset_prop: AssetProperties,
	make_real: bool = False,
) -> Optional[Tuple[Vector, Vector]]:
	"""
	Computes the asset-local bounding box `(bbox_min, bbox_max)` across all mesh
	objects in the asset.
	"""
	mesh_entries: List[Tuple[Object, Matrix]] = []

	if asset_prop.asset_type == AssetSourceType.OBJECT:
		obj = asset_prop.object
		if obj.type == "MESH":
			mesh_entries.append((obj, obj.matrix_world))

	elif asset_prop.asset_type == AssetSourceType.COLLECTION:
		coll = asset_prop.collection
		hierarchy_objs = get_collection_hierarchy(coll)
		coll_objs = set(coll.all_objects)

		local_transforms: Dict[Object, Matrix] = {}
		for obj in hierarchy_objs:
			if obj.parent in local_transforms and obj.parent in coll_objs:
				local_transforms[obj] = local_transforms[obj.parent] @ obj.matrix_parent_inverse @ obj.matrix_basis
			elif make_real:
				# spawn_make_real() places root objects directly at the target transform
				local_transforms[obj] = Matrix.Identity(4)
			else:
				# Collection instancing places objects relative to collection (0, 0, 0)
				local_transforms[obj] = obj.matrix_basis

			if obj.type == "MESH" and len(obj.data.vertices) > 0:
				mesh_entries.append((obj, local_transforms[obj]))

	if not mesh_entries:
		return None

	bbox_min = np.array([np.inf, np.inf, np.inf], dtype=np.float32)
	bbox_max = np.array([-np.inf, -np.inf, -np.inf], dtype=np.float32)

	for obj, transform in mesh_entries:
		mesh = obj.data
		vert_count = len(mesh.vertices)
		coords = np.empty(vert_count * 3, dtype=np.float32)
		mesh.vertices.foreach_get("co", coords)
		coords = coords.reshape((vert_count, 3))

		mat = np.array([tuple(row) for row in transform], dtype=np.float32)
		coords = coords @ mat[:3, :3].T + mat[:3, 3]

		bbox_min = np.minimum(bbox_min, coords.min(axis=0))
		bbox_max = np.maximum(bbox_max, coords.max(axis=0))

	return Vector(bbox_min.tolist()), Vector(bbox_max.tolist())
