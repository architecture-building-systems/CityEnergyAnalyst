import importlib
import unittest

import cea.optimization.constants as opt_constants
import cea.technologies.constants as tech_constants


class TestConstantsDeduplication(unittest.TestCase):
    def test_no_overlap_between_technologies_and_optimization_constants(self):
        # KELVIN_CONVERSION is imported from cea.constants into both modules.
        shared_imports = {"KELVIN_CONVERSION"}
        tech_names = {
            name for name in dir(tech_constants)
            if name.isupper() and name not in shared_imports
        }
        opt_names = {
            name for name in dir(opt_constants)
            if name.isupper() and name not in shared_imports
        }
        self.assertEqual(tech_names & opt_names, set())

    def test_removed_soil_and_depth_constants_absent_from_optimization(self):
        for name in ("Z0", "PSL", "CSL", "BSL"):
            self.assertFalse(hasattr(opt_constants, name), f"{name} should be removed from cea.optimization.constants")

    def test_updated_modules_import_cleanly(self):
        modules = [
            "cea.demand.hotwater_loads",
            "cea.technologies.heatpumps",
            "cea.optimization.preprocessing.preprocessing_main",
            "cea.optimization.slave.cooling_resource_activation",
            "cea.optimization.slave.seasonal_storage.design_operation",
            "cea.optimization.slave.seasonal_storage.SolarPowerHandler_incl_Losses",
        ]
        for module_name in modules:
            importlib.import_module(module_name)


if __name__ == "__main__":
    unittest.main()
