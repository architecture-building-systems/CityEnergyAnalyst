The CEA Desktop environment
===========================

CEA Desktop runs CEA in its own Python environment. It is downloaded on first launch rather than shipped inside the app,
which keeps the app small and its updates quick.

What changed
------------

Older versions of CEA used micromamba for this environment. On macOS it was in ``Documents/CityEnergyAnalyst``, and on
Windows it was installed next to the app. Newer versions create it with `pixi <https://pixi.sh>`__ in a different folder,
because:

- every package version is now fixed for each CEA release, so everyone on the same version runs the same software;
- ``Documents`` may be synced to the cloud, which is a poor place for several GB of program files;
- on Windows, CEA Desktop can now be installed and updated on its own.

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

On Windows, the uninstaller asks whether to remove the environment too. The same menu item is under **File**; press
:kbd:`Alt` to show the menu.

To repair a broken environment, remove it the same way and open CEA Desktop again to rebuild it.

Using CEA from the command line on Windows
------------------------------------------

Choose **File > Open CEA Console** in CEA Desktop (press :kbd:`Alt` to show the menu). This replaces the CEA Console
shortcuts, which opened the old environment.

Removing the old environment by hand
------------------------------------

If you kept the old environment, or CEA could not remove it, delete only the items below. The folder they are in may also
contain your projects.

On macOS, from ``Documents/CityEnergyAnalyst``:

- ``envs/cea``
- ``pkgs``
- ``conda-lock.yml``

On Windows, from the folder CEA was installed in, which is ``Documents\CityEnergyAnalyst`` unless you chose another:

- ``dependencies``
- ``CEA Console`` (shortcut)
- ``Uninstall_CityEnergyAnalyst_<version>.exe``

Then delete the shortcuts that opened them, if you have them:

- ``CEA Console`` on the Desktop
- ``CEA Console`` and ``Uninstall CityEnergy Analyst`` in the ``City Energy Analyst`` folder of the Start menu

Keep the ``app`` folder, which holds CEA Desktop itself. If CEA was installed for all users, you need administrator rights
to delete these.
