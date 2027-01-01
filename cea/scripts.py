"""
Provides the list of scripts known to the CEA - to be used by interfaces built on top of the CEA.
"""


import os
from functools import lru_cache
from itertools import product
from typing import Dict, List, Tuple, TYPE_CHECKING

import yaml
import cea
import cea.inputlocator
from cea.schemas import schemas

if TYPE_CHECKING:
    from cea.config import Configuration

SCRIPTS_YML = os.path.abspath(os.path.join(os.path.dirname(cea.__file__), 'scripts.yml'))


class CeaScript(object):
    def __init__(self, script_dict, category):
        self.name = script_dict['name']
        self.module = script_dict['module']
        self.description = script_dict.get('description', '')
        self.short_description = script_dict.get('short_description', '')
        self.interfaces = script_dict.get('interfaces', ['cli'])
        self.label = script_dict.get('label', self.name)
        self.category = category
        self.parameters = self._ensure_parameters_order(script_dict.get('parameters', []))
        self.input_files = script_dict.get('input-files', [])

    def __repr__(self):
        return '<cea %s>' % self.name

    @staticmethod
    def _ensure_parameters_order(parameters: List[str]) -> List[str]:
        """
        Ensure that the first parameter is `general:scenario` and move it to the first position.
        Some parameters depend on the scenario parameter, so it should be the first parameter to be set.

        That also means that order of parameters are important if there are dependencies between them.
        # TODO: Add tests for this
        """
        # Ignore if there is only one parameter
        if len(parameters) <= 1:
            return parameters

        try:
            scenario_in_parameters = parameters.index("general:scenario")
        except ValueError:
            # Ignore if scenario is not in parameters
            return parameters

        if scenario_in_parameters != 0:
            # Move scenario parameter to the first position, since some parameters could depend on it.
            parameters.insert(0, parameters.pop(scenario_in_parameters))

        return parameters


    def print_script_configuration(self, config: "Configuration", verb='Running'):
        """
        Print a list of script parameters being used for this run of the tool. Historically, each tool
        was responsible for printing their own parameters, but that requires manually keeping track of these
        parameters.
        """
        print(f'City Energy Analyst version {cea.__version__}')
        print(f"{verb} `cea {self.name}` with the following parameters:")
        parameters_string = []
        errors = []
        for section, parameter in config.matching_parameters(self.parameters):
            section_name = section.name
            parameter_name = parameter.name
            try:
                parameter_value = parameter.get()

                parameters_string.append(f"- {section_name}:{parameter_name} = {parameter_value}")
                parameters_string.append(f"  (default: {parameter.default})")
            except cea.ConfigError as config_error:
                errors.append(f"  - {section_name}:{parameter_name} -> {config_error}")

        print("\n".join(parameters_string))

        if errors:
            print("Errors in configuration:")
            print("\n".join(errors))
            raise cea.ConfigError("Errors in configuration detected. See above.")

    def print_missing_input_files(self, config: "Configuration"):
        schema_data = schemas(config.plugins)
        print()
        print("---------------------------")
        print("ERROR: Missing input files:")
        for method_name, path in self.missing_input_files(config):
            script_suggestions = (schema_data.get(method_name) or {}).get('created_by')
            print(f'- {path}')
            if script_suggestions:
                print(f'  (HINT: try running {", ".join(script_suggestions)})')

    def missing_input_files(self, config: "Configuration"):
        """
        Return a list of bound :py:class:`cea.inputlocator.InputLocator` method names, one for each file required as
        input for this script that is not present yet as well as the applied path searched for.
        :return: Sequence[str]
        """
        def exists(path):
            path = os.path.abspath(os.path.normpath(os.path.expanduser(path)))
            root, extension = os.path.splitext(path)
            # TODO: Remove the JSON fallback (and use os.path.exists directly) once InputLocator.read_analysis_configuration
            #  and read_network_connectivity no longer read legacy .json files from existing scenarios.
            return os.path.exists(path) or (extension == '.yml' and os.path.exists(f'{root}.json'))

        # get a locator without triggering the restricted to
        restricted_to = config.restricted_to
        config.restricted_to = None
        locator = cea.inputlocator.InputLocator(config.scenario, config.plugins)
        config.restricted_to = restricted_to

        for locator_spec in self.input_files:
            method_name, args = locator_spec[0], locator_spec[1:]
            method = getattr(locator, method_name)

            for lookup_args in self._lookup_args(config, locator, args):
                path = method(*lookup_args)
                if not exists(path):
                    yield [method_name, path]

    def _lookup_args(self, config: "Configuration", locator, args):
        """
        Return one tuple of locator arguments per file to check. A multi-choice parameter gives one per
        selected value.

        When there is nothing to look up yet (no zone buildings, or a multi-choice parameter with nothing to
        choose from), a ``{placeholder}`` stands in, so that the file is reported as missing. When there are
        choices but none is selected, there is no file to check: validating the selection is up to the script.
        """
        candidates = []
        for arg in args:
            if arg == 'building_name':
                building_names = locator.get_zone_building_names()
                candidates.append([building_names[0] if len(building_names) else '{building}'])
                continue

            # expect an fqname for the config object
            if ':' not in arg:
                raise ValueError(f"Invalid argument '{arg}' in input file specification for script '{self.name}'. "
                                 f"Expected a fully qualified parameter name like 'section:parameter'.")

            parameter = config.get_parameter(arg)
            value = parameter.get()
            if not isinstance(value, list):
                candidates.append([value])
            elif value or getattr(parameter, '_choices', None):
                candidates.append(value)
            else:
                candidates.append([f'{{{parameter.name}}}'])
        return product(*candidates)


@lru_cache(maxsize=1)
def _load_scripts_yml() -> List[CeaScript]:
    """Load and parse scripts.yml once for the lifetime of the process."""
    with open(SCRIPTS_YML, "r", encoding="utf-8") as fp:
        scripts_by_category = yaml.load(fp, Loader=yaml.CLoader)
    return [
        CeaScript(script_dict, category)
        for category, scripts in scripts_by_category.items()
        for script_dict in scripts
    ]


def list_scripts(plugins):
    """List all scripts in scripts.yml and those defined in configured plugins.
    :parameter List[CeaPlugin] plugins: the list of plugins to include in the search for scripts.
    """
    yield from _load_scripts_yml()
    for plugin in plugins:
        for category, scripts in plugin.scripts.items():
            for script_dict in scripts:
                yield CeaScript(script_dict, category)


def upstream_tool_labels(locator_methods, plugins=None) -> List[str]:
    """Labels of the tools whose outputs the given locator methods point at, per the ``created_by``
    entries in schemas.yml. Scenario inputs (``inputs/...``) are skipped: they are edited or imported,
    not produced by running a tool, so naming e.g. the Archetypes Mapper for them would mislead.
    Unknown or legacy script names are skipped too. Order follows ``locator_methods``, without duplicates.
    """
    schema_data = schemas(plugins)
    labels = []
    for method_name in locator_methods:
        entry = schema_data.get(method_name) or {}
        if str(entry.get('file_path', '')).startswith('inputs'):
            continue
        for script_name in entry.get('created_by') or []:
            try:
                label = by_name(script_name, plugins=plugins).label
            except cea.ScriptNotFoundException:
                continue
            if label not in labels:
                labels.append(label)
    return labels


def missing_prerequisites(script: CeaScript, config: "Configuration"
                          ) -> Tuple[List[Tuple[CeaScript, List[str]]], Dict[str, str]]:
    """
    Resolve everything that is missing before ``script`` can run, following ``created_by`` in schemas.yml
    through the inputs of each script that has to run first. Scripts whose outputs exist are not included.

    :return: the scripts to run first, in running order, each with the paths of the missing files it creates,
             and the missing files that no script creates (e.g. the zone geometry), as a dict of locator method
             name to path.
    """
    schema_data = schemas(config.plugins)
    prerequisites: List[CeaScript] = []
    missing_files: Dict[str, List[str]] = {}
    missing_inputs: Dict[str, str] = {}
    visited = {script.name}

    def visit(current: CeaScript):
        for method_name, path in current.missing_input_files(config):
            creators = (schema_data.get(method_name) or {}).get('created_by')
            if not creators:
                missing_inputs.setdefault(method_name, path)
                continue
            for creator_name in creators:
                creator = by_name(creator_name, plugins=config.plugins)
                paths = missing_files.setdefault(creator.name, [])
                if path not in paths:
                    paths.append(path)
                if creator.name in visited:
                    continue
                visited.add(creator.name)
                visit(creator)
                prerequisites.append(creator)

    visit(script)
    return [(prerequisite, missing_files[prerequisite.name]) for prerequisite in prerequisites], missing_inputs


def by_name(script_name, plugins=None):
    """
    Returns a CeaScript object by name.

    :parameter str script_name: The name of the script to return (e.g. "demand")
    :parameter List[CeaPlugin]: The list of plugins to include in the search.
    """
    if plugins is None:
        plugins = []

    for script in list_scripts(plugins):
        # Convert script names that use "_" instead of "-"
        if script.name == script_name.replace("_", "-"):
            return script
    raise cea.ScriptNotFoundException('Invalid script name: %s' % script_name)


def tool_ref(script_name, plugins=None) -> str:
    """Reference to a tool for user-facing messages, e.g. ``'<label>' (cea <script-name>)``.

    The label comes from scripts.yml, so messages stay correct when a label changes.
    """
    return f"'{by_name(script_name, plugins=plugins).label}' (cea {script_name})"


def for_interface(interface, plugins):
    """Return the list of CeaScript instances that are listed for the interface

    :parameter str interface: The interface to filter the scripts by (see interfaces key in scripts.yml) e.g. "cli"
    :parameter List[CeaPlugin] plugins: The list of plugins to include in the search.
    """
    return [script for script in list_scripts(plugins) if interface in script.interfaces]


