"""Test MC Model spawning by iterating through whole list.

Will be slow, spawning each one, and listing which ones have errors.
"""

import bpy

# Limit the number of models to spawn, or -1 or 0 for all
MAX_CHECK = -1

# For visualizing or creating a simple asset library. It will get crazy slow
# if MAX_CHECK is large!
PLACE_IN_GRID = True
SPACING = 2  # Spacing between each model in meters.


def check_models(context):
	bpy.ops.mcprep.reload_models()

	scn_props = context.scene.mcprep_props
	scn_props.model_list_index = 0

	exceptions = []
	successful = []

	count = len(scn_props.model_list)
	prior_obj = None

	print("Total to process: ", count)
	if MAX_CHECK <= 0:
		print("Will attempt to load all models")
	elif count > MAX_CHECK:
		print("Limited to ", MAX_CHECK)
		count = MAX_CHECK

	width = int(count**0.5)

	for index in range(len(scn_props.model_list)):
		# scn_props.model_list_index = index
		model = scn_props.model_list[index]

		try:
			bpy.ops.mcprep.spawn_model(filepath=model.filepath, skipUsage=True)

			new_obj = context.object
			if new_obj != prior_obj:
				prior_obj = new_obj
			else:
				exceptions.append([model.name, "object was same between iteration"])
				print("Object was the same between iterations")
				break
			if len(new_obj.data.vertices) < 4:
				exceptions.append([model.name, "Not enough geo generated"])
				print("#{} {} failed".format(
					index, model.name))
			elif new_obj.active_material is None:
				exceptions.append([model.name, "No material applied, but still imported"])
				print("#{} {} failed".format(
					index, model.name))
			else:
				successful.append(model.name)
		except Exception as err:
			exceptions.append([model.name, str(err)])
			print(f"{model.name} failed")
		finally:
			print("#{}/{}".format(index, count))

		if PLACE_IN_GRID:
			row = index // width
			col = index % width
			bpy.context.object.location = (row * SPACING, col * SPACING, 0)

		else:
			bpy.ops.object.delete(use_global=True)

		if MAX_CHECK > 0 and MAX_CHECK <= index:
			break

	print("Succeeded: {}, failed: {}".format(
		len(successful),
		len(exceptions)))

	if not exceptions:
		print("No failures!")
	else:
		print("Those that failed:")
		for itm in exceptions:
			print("{}: {}".format(itm[0], itm[1]))


check_models(bpy.context)
print("Finished check")
