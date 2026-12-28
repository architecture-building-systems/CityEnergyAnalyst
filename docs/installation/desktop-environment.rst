The CEA Desktop environment
===========================

CEA Desktop runs CEA in its own Python environment. It is downloaded on first launch rather than shipped inside the app,
which keeps the app small and its updates quick.

What changed
------------

Older versions of CEA Desktop on macOS created this environment with micromamba in ``Documents/CityEnergyAnalyst``. Newer
versions create it with `pixi <https://pixi.sh>`__ in a different folder, because:

- every package version is now fixed for each CEA release, so everyone on the same version runs the same software;
- ``Documents`` may be synced by iCloud, which is a poor place for several GB of program files.

The first time you open a version with this change, it finds the old environment, sets up the new one, and removes the old
one if you agree. Your projects are not touched.

Where it is
-----------

- macOS: ``~/Library/Application Support/CityEnergyAnalyst-GUI/cea-env``
- Windows: ``%LOCALAPPDATA%\cea-env``

Removing it
-----------

Moving CEA Desktop to the Trash on macOS does not remove the environment. Before uninstalling, choose
**Remove CEA environment...** from the app's menu. If the app is already gone, delete the folder above.

To repair a broken environment, remove it the same way and open CEA Desktop again to rebuild it.

Removing the old macOS environment by hand
------------------------------------------

If you kept the old environment, delete only these items from ``Documents/CityEnergyAnalyst``. The folder may also contain
your projects.

- ``envs/cea``
- ``pkgs``
- ``conda-lock.yml``
