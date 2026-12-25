import contextlib
import os
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Iterable, List, Optional, Set, Tuple, Union, cast

import bpy
from bpy.types import (
	BlendData,
	BlendDataCollections,
	BlendDataObjects,
	Collection,
	Context,
	Object,
)

from ...conf import env
from ...materials import generate
from .. import spawn_util
from .blender_utils import (
	delete_objects_batch,
	get_collection_hierarchy,
	get_exclude_collection,
	normalize_asset_name,
	reset_collection_root_location,
	set_noswap_flag,
)
from .models import (
	AssetProperties,
	AssetSourceType,
	ExternalAssetIndex,
	SwapSession,
	external_asset_index,
	get_meshswap_props,
)

# =============================================================================
# LIBRARY VISIBILITY EVALUATION
# =============================================================================

class VisProp(str, Enum):
	"""
	Standardized keys for Meshswap custom visibility properties.

	- `EXCLUDE`: Self and all children are excluded.
	- `HIDE_CHILDREN`: Self is included; children are excluded.
	- `HIDE_SELF`: Self is excluded; children are included.
	- `FORCE_INCLUDE`: Overrides any parent exclude flag.
	"""

	EXCLUDE = "exclude_from_list"
	HIDE_CHILDREN = "hide_children_list"
	HIDE_SELF = "hide_from_list"
	FORCE_INCLUDE = "force_include"


# --- Library Outliner & Visibility Evaluation ---
@dataclass
class NodeState:
	"""
	Tracks whether a block asset is visible in the meshswap spawn list,
	including the reason for its visibility state.
	"""

	is_visible: bool = True
	reason: Optional[str] = None


@dataclass
class HierarchyEvaluator:
	"""
	Evaluates and stores the visibility states of linked library collections and objects
	to determine which assets are allowed to appear in the meshswap spawn list.

	Note:
		If a collection and an object share the same generalized name, the collection
		takes priority and will be shown/appended instead of the object.
	"""

	collections: Dict[str, NodeState] = field(default_factory=dict)
	objects: Dict[str, NodeState] = field(default_factory=dict)

	def _determine_visibility(self, item: Union[Collection, Object], inherited_source: str) -> NodeState:
		"""Evaluates visibility rules for object or collection based on `item`'s custom properties."""
		props = get_meshswap_props(item)

		if VisProp.FORCE_INCLUDE in props:
			return NodeState(is_visible=True, reason="Force Included")

		if VisProp.EXCLUDE in props:
			return NodeState(is_visible=False, reason="Excluded")

		if VisProp.HIDE_SELF in props:
			return NodeState(is_visible=False, reason="Excluded Self, Show Children")

		if inherited_source:
			return NodeState(is_visible=False, reason=f"Excluded Child by '{inherited_source}'")

		return NodeState(is_visible=True)

	def evaluate_library(self, all_cols: Iterable[Collection], all_objs: Iterable[Object]) -> Tuple[Set[str], Set[str]]:
		"""
		Evaluate library visibility rules and return the visible collection/object names.

		Objects not contained by any collection are evaluated separately because they
		cannot be reached through collection traversal.

		Args:
			all_cols: An iterable of Blender collection datablocks to evaluate.
			all_objs: An iterable of Blender object datablocks to evaluate.

		Returns:
			A tuple containing two sets:
				- A set of names for all visible collections.
				- A set of names for all visible objects.
		"""
		valid_obj_names = {obj.name for obj in all_objs}

		child_cols = {child.name for col in all_cols for child in col.children}
		root_cols = [col for col in all_cols if col.name not in child_cols]

		# Traverse
		visited: Set[str] = set()
		for root_col in root_cols:
			self.traverse(root_col, "", visited, valid_obj_names)

		# Evaluate objects not placed inside ANY collection (Orphans)
		objs_in_cols = {obj.name for col in all_cols for obj in col.objects}
		for obj in all_objs:
			if obj.parent is None and obj.name not in objs_in_cols:
				props = get_meshswap_props(obj)
				is_excl = VisProp.EXCLUDE in props
				self.objects[obj.name] = NodeState(
					is_visible=not is_excl,
					reason="Excluded" if is_excl else "Orphaned Root",
				)

		return (
			{col for col, vis in self.collections.items() if vis.is_visible},
			{obj for obj, vis in self.objects.items() if vis.is_visible},
		)

	def traverse(self, coll: Collection, inherited_source: str, visited: Set[str], valid_obj_names: Set[str]) -> None:
		"""Apply visibility rules recursively through a linked collection hierarchy."""
		if coll.name in visited:
			return
		visited.add(coll.name)

		# Evaluate Collection State
		self.collections[coll.name] = self._determine_visibility(coll, inherited_source)

		# Determine the exclusion source inherited by descendants.
		pass_down_source = inherited_source
		props = get_meshswap_props(coll)

		if VisProp.FORCE_INCLUDE in props:
			pass_down_source = ""
		elif VisProp.EXCLUDE in props or VisProp.HIDE_CHILDREN in props:
			pass_down_source = coll.name
		elif VisProp.HIDE_SELF in props:
			pass_down_source = ""

		# Recurse through child collections.
		for child in coll.children:
			self.traverse(child, pass_down_source, visited, valid_obj_names)

		# Process objects inside this collection.
		for obj in coll.objects:
			if obj.name in valid_obj_names and not obj.parent:
				self.objects[obj.name] = self._determine_visibility(obj, pass_down_source)


# =============================================================================
# LIBRARY INDEXING & CACHING
# =============================================================================

def index_external_assets(context: Context, clear: bool = False) -> ExternalAssetIndex:
	"""Scans and builds the cache list of **visible** assets in the external `.blend` library."""

	meshswap_path = bpy.path.abspath(context.scene.meshswap_path)

	if clear or external_asset_index.path != meshswap_path:
		external_asset_index.clear()
		external_asset_index.path = meshswap_path

	if not external_asset_index.is_empty() or not os.path.isfile(meshswap_path):
		return external_asset_index

	# MODERN BLENDER (3.2+)
	if hasattr(bpy.data, "temp_data"):
		with bpy.data.temp_data() as temp:
			with temp.libraries.load(meshswap_path, link=True) as (data_from, data_to):
				data_to.collections = spawn_util.filter_collections(data_from)
				data_to.objects = data_from.objects

			evaluator = HierarchyEvaluator()
			visible_cols, visible_objs = evaluator.evaluate_library(data_to.collections, data_to.objects)

			external_asset_index.collections.update(visible_cols)
			external_asset_index.objects.update(visible_objs)

	# LEGACY BLENDER (< 3.2)
	else:
		loaded_collections: list[Collection] = []
		loaded_objects: list[Object] = []
		try:
			# Using link=True to have a lighter RAM footprint
			with bpy.data.libraries.load(meshswap_path, link=True) as (data_from, data_to):
				data_to.collections = spawn_util.filter_collections(data_from)
				data_to.objects = data_from.objects

			loaded_collections = [col for col in data_to.collections if col]
			loaded_objects = [obj for obj in data_to.objects if obj]

			evaluator = HierarchyEvaluator()
			visible_cols, visible_objs = evaluator.evaluate_library(loaded_collections, loaded_objects)

			external_asset_index.collections.update(visible_cols)
			external_asset_index.objects.update(visible_objs)

		finally:
			delete_objects_batch(loaded_objects)

			for coll in loaded_collections:
				with contextlib.suppress(ReferenceError):
					bpy.data.collections.remove(coll)

	return external_asset_index


# =============================================================================
# ASSET IMPORT & LINK HANDLERS
# =============================================================================

def _deduplicate_import(
	imported_items: Set[Union[Object, Collection]],
	requested_items: Set[Union[Object, Collection]],
	already_imported_assets: Dict[str, Union[Object, Collection]],
	imported_collections: Set[Collection],
	datablock: Union[BlendDataObjects, BlendDataCollections],
) -> None:
	for item in list(imported_items):
		if item in requested_items:
			continue

		# A dependency may already belong to a newly imported collection;
		# remapping it independently would break that imported hierarchy.
		if isinstance(item, Object) and any(item.name in col.all_objects for col in imported_collections):
			continue
		elif isinstance(item, Collection) and any(item.name in col.children for col in imported_collections):
			continue

		matching_existing_item = already_imported_assets.get(normalize_asset_name(item.name))
		if matching_existing_item and matching_existing_item != item:
			item.user_remap(matching_existing_item)
			imported_items.remove(item)
			datablock.remove(item)


def _append_or_link_asset(
	filepath: str,
	asset_name: str,
	move_to_col: Collection,
	asset_type: AssetSourceType,
	link: bool = True
) -> Optional[Union[List[Object], List[Collection]]]:
	"""
	Append or link an asset from an external `.blend` file.

	Blender may also load dependency objects such as modifier targets. Those
	dependencies are kept in the MCprep exclude collection and, in append mode,
	reused when an equivalent MCprep-owned dependency is already present.

	Args:
		filepath: Path to the .blend file.
		asset_name: Name of the asset to append/link.
		move_to_col: The collection where to move import and dependencies to.
		asset_type: Enum indicating whether to append/link an object or collection.
		link: If True, link the asset; if False, append it.

	Returns:
		The appended/linked objects/collections or None if not found.
	"""
	if not os.path.isfile(filepath):
		return None

	# Dependency datablocks are not limited to the explicitly requested asset,
	# so snapshot the scene before loading to identify everything imported.
	initial_scene_objects = set(bpy.data.objects)
	initial_scene_collections = set(bpy.data.collections)

	with bpy.data.libraries.load(filepath, link=link) as (raw_from, raw_to):
		data_from = cast(BlendData, raw_from)
		data_to = cast(BlendData, raw_to)

		if asset_type == AssetSourceType.OBJECT and asset_name in data_from.objects:
			data_to.objects = [asset_name]
		elif asset_type == AssetSourceType.COLLECTION and asset_name in data_from.collections:
			data_to.collections = [asset_name]
		else:
			return None

	# Keep explicit assets protected (they are what we asked for);
	# they may have the same normalized name as
	# an existing dependency and must not be deduplicated accidentally;

	requested_objs = set(data_to.objects)
	requested_cols = set(data_to.collections)

	imported_objects = set(bpy.data.objects) - initial_scene_objects
	imported_collections = set(bpy.data.collections) - initial_scene_collections

	# DEDUPLICATION (For Append Mode)
	if not link:
		# Limit deduplication to assets already owned by MCprep to avoid replacing user's objects/collections
		already_imported_objects = {normalize_asset_name(o.name): o for o in move_to_col.all_objects}
		already_imported_collections = {normalize_asset_name(c.name): c for c in move_to_col.children}

		_deduplicate_import(imported_objects, requested_objs, already_imported_objects, imported_collections, bpy.data.objects)
		_deduplicate_import(imported_collections, requested_cols, already_imported_collections, imported_collections, bpy.data.collections)

	# Move Col/Objs to target collection
	for col in imported_collections:
		if col == move_to_col or col.name in move_to_col.children:
			continue
		move_to_col.children.link(col)
		set_noswap_flag(col)

	collection_objects = set(move_to_col.all_objects)
	for obj in imported_objects:
		if obj not in collection_objects:
			move_to_col.objects.link(obj)
		set_noswap_flag(obj)

	if requested_objs:
		return list(requested_objs)
	if requested_cols:
		return list(requested_cols)

	return None


def checkExternal(session: SwapSession, name: str) -> Optional[AssetProperties]:
	"""
	Retrieves asset properties and instances from the external library or cache.

	Returns:
		The AssetProperties configuration of block asset name if found and loaded successfully, otherwise None.
	"""
	if name in session.loaded_assets.failed:
		return None

	mesh_swap_path = session.context.scene.meshswap_path

	canon_name, _ = generate.get_mc_canonical_name(name)
	name_remap = env.json_data["blocks"]["canon_mapping_block"].get(canon_name)

	asset_type = None

	# Prioritize the remapped canonical name if it exists, otherwise fall back to original name
	names_to_check = [name_remap, name] if name_remap else [name]

	for test_name in names_to_check:
		if test_name in session.external_lib_index.collections:
			asset_type = AssetSourceType.COLLECTION
			name = test_name
			break
		if test_name in session.external_lib_index.objects:
			asset_type = AssetSourceType.OBJECT
			name = test_name
			break

	if not asset_type:
		session.loaded_assets.failed.add(name)
		return None

	imported_obj = None
	imported_coll = None
	exclude_col = get_exclude_collection(session.context)
	props = AssetProperties(importName=name)

	# --- COLLECTION ASSET SWAP ---
	if asset_type == AssetSourceType.COLLECTION:
		cached_coll = session.loaded_assets.get_collection(name)

		if cached_coll:
			imported_coll = cached_coll
		else:
			imported_asset = _append_or_link_asset(
				mesh_swap_path,
				name,
				move_to_col=exclude_col,
				asset_type=AssetSourceType.COLLECTION,
				link=session.link_assets,
			)

			if imported_asset:
				imported_coll = imported_asset[0]
				session.loaded_assets.collections[name] = imported_coll  # Store Collection pointer
				reset_collection_root_location(imported_coll)
			else:
				session.loaded_assets.failed.add(name)
				return None

		# Apply properties from the Collection first (highest priority, overwrites defaults),
		# then walk top-down through every MESH object in the hierarchy.
		props.apply_custom_properties(imported_coll, overwrite=True)

		for obj in get_collection_hierarchy(imported_coll, allowed_types={"MESH"}):
			props.apply_custom_properties(obj, overwrite=False)

	# --- OBJECT ASSET SWAP ---
	elif asset_type == AssetSourceType.OBJECT:
		cached_obj = session.loaded_assets.get_object(name)

		if cached_obj:
			imported_obj = cached_obj
		else:
			imported_asset = _append_or_link_asset(
				mesh_swap_path,
				name,
				move_to_col=exclude_col,
				asset_type=AssetSourceType.OBJECT,
				link=session.link_assets,
			)

			if imported_asset:
				imported_obj = imported_asset[0]
				session.loaded_assets.objects[name] = imported_obj
				imported_obj.location = (0.0, 0.0, 0.0)
			else:
				session.loaded_assets.failed.add(name)
				return None

		props.apply_custom_properties(imported_obj)

	# Store memory pointers and states
	props.object = imported_obj
	props.collection = imported_coll
	props.asset_type = asset_type

	# THIS MUST RUN AGAIN AFTER IMPORTS TO ENSURE ALL DEPENDENCIES ARE HIDDEN
	get_exclude_collection(session.context)

	return props
