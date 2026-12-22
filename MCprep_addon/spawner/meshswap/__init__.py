import importlib

modules = [
	"meshswap_config",
	"models",
	"debug",
	"blender_utils",
	"math_utils",
	"handlers",
	"asset_io",
	"scanner",
	"clustering",
	"orientation",
	"instancer",
	"candidate_resolver",
	"meshswap_operators",
]

for module in modules:
	if module in locals():
		print(f"RELOADING {module.upper()}")
		importlib.reload(locals()[module])
	else:
		print(f"IMPORTING {module.upper()}")
		locals()[module] = importlib.import_module(f".{module}", package=__package__)

def register():
	meshswap_operators.register()

def unregister():
	meshswap_operators.unregister()
