import unittest

import pandas as pd

from cea.datamanagement.archetypes_mapper import calculate_average_multiuse

USES = ['OFFICE', 'RETAIL', 'RESTAURANT', 'PARKING']
USE_DB = pd.DataFrame({'use_type': USES, 'Occ_m2p': [14.0, 8.0, 2.0, 0.0]})


def _average_occ_m2p(rows):
    properties_df = pd.DataFrame(
        rows, columns=['name', 'use_type1', 'use_type1r', 'use_type2', 'use_type2r', 'use_type3', 'use_type3r'])
    properties_df['Occ_m2p'] = 0.0
    result = calculate_average_multiuse(['Occ_m2p'], properties_df, {}, USES, USE_DB)
    return result.set_index('name')['Occ_m2p']


class TestMultiuseOccupantDensity(unittest.TestCase):
    def test_occupant_density_is_area_weighted_harmonic_mean(self):
        result = _average_occ_m2p([
            ['B1', 'OFFICE', 0.5, 'RETAIL', 0.5, 'NONE', 0.0],
            ['B2', 'RESTAURANT', 0.2, 'PARKING', 0.8, 'NONE', 0.0],
            ['B3', 'OFFICE', 1.0, 'NONE', 0.0, 'NONE', 0.0],
            ['B4', 'PARKING', 1.0, 'NONE', 0.0, 'NONE', 0.0],
        ])
        self.assertAlmostEqual(result['B1'], 1 / (0.5 / 14 + 0.5 / 8))  # ~10.18 m2/p
        self.assertAlmostEqual(result['B2'], 10.0)
        self.assertAlmostEqual(result['B3'], 14.0)  # single use is unchanged
        self.assertEqual(result['B4'], 0.0)  # no people

    def test_occupant_weighted_average_keeps_nan_and_zero_cases(self):
        db = pd.DataFrame({'use_type': USES, 'Occ_m2p': [14.0, 8.0, 2.0, 0.0],
                           'X_ghp': [10.0, 20.0, float('nan'), 5.0]})
        properties_df = pd.DataFrame(
            [['B1', 'OFFICE', 0.5, 'RETAIL', 0.5, 'NONE', 0.0],
             ['B2', 'RESTAURANT', 1.0, 'NONE', 0.0, 'NONE', 0.0],  # NaN database value, people present
             ['B3', 'PARKING', 1.0, 'NONE', 0.0, 'NONE', 0.0]],  # nobody present
            columns=['name', 'use_type1', 'use_type1r', 'use_type2', 'use_type2r', 'use_type3', 'use_type3r'])
        properties_df['X_ghp'] = 0.0
        densities = {'OFFICE': 1 / 14, 'RETAIL': 1 / 8, 'RESTAURANT': 1 / 2, 'PARKING': 0.0}
        result = calculate_average_multiuse(['X_ghp'], properties_df, densities, USES, db).set_index('name')['X_ghp']
        self.assertAlmostEqual(result['B1'], (0.5 / 14 * 10 + 0.5 / 8 * 20) / (0.5 / 14 + 0.5 / 8))
        self.assertTrue(pd.isna(result['B2']))
        self.assertEqual(result['B3'], 0.0)


if __name__ == '__main__':
    unittest.main()
