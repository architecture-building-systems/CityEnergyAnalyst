Installation guide for Windows
==============================

.. include:: ../common/cea-interfaces.rst

Step 1: Download and install CEA Desktop App
--------------------------------------------

Follow these instructions to install CEA Desktop App on Windows *(tested with Windows 10 and above)*.

#. Download the latest version of CEA `here <https://www.cityenergyanalyst.com/#downloads>`__.
#. Open the installer and follow the instructions

.. note:: For previous releases check `here <https://github.com/architecture-building-systems/CityEnergyAnalyst/releases/>`__.


Step 2: Run CEA Desktop App
---------------------------

#. Find CEA-4 Desktop in the Start menu and open it
#. Start using CEA Dashboard

The first launch needs an internet connection and several GB of free disk space, because CEA Desktop downloads the
Python environment that runs CEA. See :doc:`desktop-environment` for where it is kept and how to remove it.

Troubleshooting
----------------

The installer keeps a log, even after a failed install, at::

    %APPDATA%\CEA-4 Desktop\logs\installer.log

Please attach this file when reporting an installation issue - see below.

.. include:: installation-footer.rst