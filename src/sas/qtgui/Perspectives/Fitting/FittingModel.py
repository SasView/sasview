"""
FittingModel: the state and logic of one fit page, without Qt.

FittingWidget is the view. It owns the widgets, the parameter tables, the
threads and the undo stack, calls this model with plain Python values and
uses the return values. This module must not import PySide6, GuiUtils,
FittingUtilities or any widget module, and the model never calls the view.
"""
import copy
import json
import logging
import os
from collections import defaultdict

import numpy as np

from sasmodels import generate, modelinfo
from sasmodels.sasview_model import MODELS, MultiplicationModel, load_standard_models

from sas.qtgui.Perspectives.Fitting.FittingCalc import getWeight
from sas.qtgui.Perspectives.Fitting.FittingLogic import FittingLogic
from sas.qtgui.Plotting.PlotterData import Data2D
from sas.qtgui.Utilities.CategoryInstaller import CategoryInstaller
from sas.sascalc.fit.BumpsFitting import BumpsFit as Fit
from sas.system.user import find_plugins_dir

logger = logging.getLogger(__name__)

CATEGORY_STRUCTURE = "Structure Factor"
CATEGORY_CUSTOM = "Plugin Models"


class FittingModel:
    """
    State and logic of one fit page.

    The kernel lives on the current FittingLogic (``self.logic.kernel_module``),
    one per dataset, and other code may set its parameters directly.
    """
    def __init__(self, tab_id: int, q_range_min: float, q_range_max: float, npts: int) -> None:
        # Identity. To keep with previous SasView values, use 200 as the page id offset
        self.tab_id = tab_id
        self.page_id = 200 + tab_id

        # Data. One FittingLogic per dataset; several for batch fitting.
        # Each logic holds a single Data1D/Data2D object.
        self._logic = [FittingLogic()]
        self.data_index = 0
        # Measured data loaded (False on a theory page)
        self.data_is_loaded = False
        self.is2D = False
        self.is_batch_fitting = False
        self.is_chain_fitting = False

        # Kernel
        self.model_is_loaded = False
        # Copy of the kernel taken when a fit starts
        self.kernel_module_copy = None

        # Fit
        self.fit_started = False
        self.chi2 = None
        # Fitting just ran - don't recalculate chi2
        self.fitResults = False
        self.main_params_to_fit = []

        # Fit options
        self.q_range_min = q_range_min
        self.q_range_max = q_range_max
        self.npts = npts
        self.log_points = True
        self.weighting = 0

        # Model catalog. {model name: model class}
        self.models = {}
        # Plugin models {name: model class}, supplied by the view
        self.custom_models = {}
        self.plugins = []
        self.master_category_dict = defaultdict(list)
        self.by_model_dict = defaultdict(list)
        self.model_enabled_dict = defaultdict(bool)

        # Last calculated theory
        self.model_data = None

    @property
    def logic(self) -> FittingLogic:
        # make sure the logic contains at least one element
        assert self._logic
        # logic connected to the currently shown data
        return self._logic[self.data_index]

    @property
    def data(self):
        return self.logic.data

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------

    def setDatasets(self, datasets: list, batch: bool = False) -> bool:
        """
        Set the datasets of this page.

        ``batch`` marks the page for batch fitting, even with one dataset.
        A single dataset updates the existing logic in place, keeping its kernel.
        Several datasets get a fresh logic each, without a kernel.
        Returns True if the logics were replaced.
        """
        if batch:
            self.is_batch_fitting = True
        if len(datasets) == 1:
            self._logic[0].data = datasets[0]
            replaced = False
        else:
            self._logic = [FittingLogic(data=data) for data in datasets]
            replaced = True
        self.is2D = isinstance(self.logic.data, Data2D)
        self.data_is_loaded = True
        return replaced

    def updateQRange(self) -> None:
        """
        Take the Q range and the number of points from the loaded data
        """
        if self.data_is_loaded:
            self.q_range_min, self.q_range_max, self.npts = self.logic.computeDataRange()

    def createDefaultDataset(self) -> None:
        """
        Generate default Dataset 1D/2D for the given model
        """
        # Create default datasets if no data passed
        if self.is2D:
            qmax = self.q_range_max/np.sqrt(2)
            qstep = self.npts
            self.logic.createDefault2dData(qmax, qstep, self.tab_id)
            return
        elif self.log_points:
            qmin = -10.0 if self.q_range_min < 1.e-10 else np.log10(self.q_range_min)
            qmax = 10.0 if self.q_range_max > 1.e10 else np.log10(self.q_range_max)
            interval = np.logspace(start=qmin, stop=qmax, num=self.npts, endpoint=True, base=10.0)
        else:
            interval = np.linspace(start=self.q_range_min, stop=self.q_range_max,
                                   num=int(self.npts), endpoint=True)
        self.logic.createDefault1dData(interval, self.tab_id)

    def addWeightingToData(self, data):
        """
        Adds weighting contribution to fitting data
        """
        if not self.data_is_loaded:
            # no weighting for theories (dy = 0)
            return data
        new_data = copy.deepcopy(data)
        # Send original data for weighting
        weight = getWeight(data=data, is2d=self.is2D, flag=self.weighting)
        if self.is2D:
            new_data.err_data = weight
        else:
            new_data.dy = weight

        return new_data

    # ------------------------------------------------------------------
    # Model catalog
    # ------------------------------------------------------------------

    def readCategoryInfo(self) -> None:
        """
        Reads the categories in from file
        """
        self.master_category_dict = defaultdict(list)
        self.by_model_dict = defaultdict(list)
        self.model_enabled_dict = defaultdict(bool)

        categorization_file = CategoryInstaller.get_user_file()
        if not os.path.isfile(categorization_file):
            categorization_file = CategoryInstaller.get_default_file()
        with open(categorization_file, 'rb') as cat_file:
            self.master_category_dict = json.load(cat_file)
            self.regenerateModelDict()

        # Load the model dict
        models = load_standard_models()
        for model in models:
            self.models[model.name] = model

        self.readCustomCategoryInfo()

    def readCustomCategoryInfo(self) -> None:
        """
        Reads the custom model category
        """
        #Looking for plugins
        self.plugins = list(self.custom_models.values())
        plugin_list = []
        for name, plug in self.custom_models.items():
            self.models[name] = plug
            plugin_list.append([name, True])
        if plugin_list:
            self.master_category_dict[CATEGORY_CUSTOM] = plugin_list
        # Adding plugins classified as structure factor to 'CATEGORY_STRUCTURE' list
        if CATEGORY_STRUCTURE in self.master_category_dict:
            plugin_structure_list = [
                [name, True] for name, plug in self.custom_models.items()
                if plug.is_structure_factor
                and [name, True] not in self.master_category_dict[CATEGORY_STRUCTURE]
            ]
            if plugin_structure_list:
                self.master_category_dict[CATEGORY_STRUCTURE].extend(plugin_structure_list)

    def regenerateModelDict(self) -> None:
        """
        Regenerates self.by_model_dict which has each model name as the
        key and the list of categories belonging to that model
        along with the enabled mapping
        """
        self.by_model_dict = defaultdict(list)
        master_category_list_iterator = self.master_category_dict.copy()
        for category in master_category_list_iterator:
            for (model, enabled) in master_category_list_iterator[category]:
                if model not in MODELS:
                    logging.warning(f"The model {model} is no longer available in sasmodels. It will be ignored.")
                    self.master_category_dict[category].remove([model, enabled])
                    continue
                self.by_model_dict[model].append(category)
                self.model_enabled_dict[model] = enabled

    # ------------------------------------------------------------------
    # Kernel
    # ------------------------------------------------------------------

    def modelName(self) -> str:
        """
        Returns model name, by default M<tab#>, e.g. M1, M2
        """
        return f"M{self.tab_id}"

    def loadKernel(self, model_name: str, is_plugin: bool) -> bool:
        """
        Load the parameter table of the named model and instantiate it as
        the kernel of the current logic.
        Returns False, leaving the kernel unchanged, if the model file cannot be found.
        """
        name = model_name
        kernel_module = None
        if is_plugin:
            # custom kernel load requires full path
            name = os.path.join(find_plugins_dir(), model_name+".py")
        try:
            kernel_module = generate.load_kernel_module(name)
        except ModuleNotFoundError:
            pass
        except FileNotFoundError:
            # can happen when name attribute not the same as actual filename
            pass

        if kernel_module is None:
            # mismatch between "name" attribute and actual filename.
            curr_model = self.models[model_name]
            filename = getattr(curr_model, 'filename', None)
            if filename is None:
                logger.error("Can't find the model file for %s", model_name)
                return False
            name, _ = os.path.splitext(os.path.basename(filename))
            try:
                kernel_module = generate.load_kernel_module(name)
            except ModuleNotFoundError as ex:
                logger.error("Can't find the model "+ str(ex))
                return False

        if hasattr(kernel_module, 'model_info'):
            # for sum/multiply models
            self.logic.model_parameters = kernel_module.model_info.parameters

        elif hasattr(kernel_module, 'parameters'):
            # built-in and custom models
            info = modelinfo.make_model_info(kernel_module)
            self.logic.model_parameters = info.parameters

        elif hasattr(kernel_module, 'Model') and hasattr(kernel_module.Model, "_model_info"):
            # this probably won't work if there's no model_info, but just in case
            self.logic.model_parameters = kernel_module.Model._model_info.parameters
        else:
            # no parameters - default to blank table
            msg = f"No parameters found in model '{model_name}'."
            logger.warning(msg)
            self.logic.model_parameters = modelinfo.ParameterTable([])

        # Instantiate the current sasmodel
        self.logic.kernel_module = self.models[model_name]()

        # Change the model name to a monicker
        self.logic.kernel_module.name = self.modelName()
        return True

    def addStructureFactor(self, structure_factor: str) -> tuple:
        """
        Combine the named structure factor with the current kernel into P(Q)*S(Q),
        or make it the kernel if there is none.
        Returns the parameter tables to show: (S(Q) parameters, product-only
        parameters or None).
        """
        kernel_module = self.models[structure_factor]()

        if self.logic.kernel_module is None:
            # Structure factor is the only selected model; build it and show all its params
            self.logic.kernel_module = kernel_module
            self.logic.kernel_module.name = self.modelName()
            return self.logic.kernel_module._model_info.parameters, None

        # Assure we only have one volfraction shown
        return self._volfraction_hack(kernel_module)

    def _volfraction_hack(self, s_kernel) -> tuple:
        """
        Only show volfraction once if it appears in both P and S models.
        Issues SV:1280, SV:1295, SM:219, SM:199, SM:101
        """
        from sasmodels.product import RADIUS_MODE_ID, STRUCTURE_MODE_ID, VOLFRAC_ID

        product_params = None
        p_kernel = self.logic.kernel_module
        # need to reset multiplicity to get the right product
        if p_kernel.is_multiplicity_model:
            p_kernel.multiplicity = p_kernel.multiplicity_info.number

        self.logic.kernel_module = MultiplicationModel(p_kernel, s_kernel)
        # Modify the name to correspond to shown items
        self.logic.kernel_module.name = self.modelName()

        # TODO: set model layout in sasmodels
        info = self.logic.kernel_module._model_info
        p_info = p_kernel._model_info
        s_info = s_kernel._model_info

        def par_index(info, key):
            for k, p in enumerate(info.parameters.kernel_parameters):
                if p.id == key:
                    return k
            return -1
        p_volfrac_id = par_index(p_info, VOLFRAC_ID)
        s_volfrac_id = par_index(s_info, VOLFRAC_ID)
        s_pars = s_info.parameters.kernel_parameters[:]
        if p_volfrac_id >= 0 and s_volfrac_id >= 0:
            del s_pars[s_volfrac_id]

        er_mode_id = par_index(info, RADIUS_MODE_ID)
        interaction_mode_id = par_index(info, STRUCTURE_MODE_ID)
        extras = []
        if interaction_mode_id >= 0:
            extras.append(info.parameters.kernel_parameters[interaction_mode_id])
        if (er_mode_id >= 0):
            extras.append(info.parameters.kernel_parameters[er_mode_id])

        s_params = modelinfo.ParameterTable(s_pars)
        product_params = modelinfo.ParameterTable(extras)

        return (s_params, product_params)

    def shellNamesList(self) -> list[str]:
        """
        Returns list of names of all multi-shell parameters
        E.g. for sld[n], radius[n], n=1..3 it will return
        [sld1, sld2, sld3, radius1, radius2, radius3]
        """
        multi_names = [p.name[:p.name.index('[')] for p in self.logic.model_parameters.iq_parameters if '[' in p.name]
        top_index = self.logic.kernel_module.multiplicity_info.number
        shell_names = []
        for i in range(1, top_index+1):
            for name in multi_names:
                shell_names.append(name+str(i))
        return shell_names

    def allParamNames(self) -> list[str]:
        """
        Returns a list of all parameter names defined on the current model
        """
        all_params = self.logic.kernel_module._model_info.parameters.kernel_parameters
        all_params = list(self.logic.kernel_module.details)

        # all_param_names = [param.name for param in all_params]
        # Assure scale and background are always included
        # if 'scale' not in all_param_names:
        #    all_param_names.append('scale')
        # if 'background' not in all_param_names:
        #    all_param_names.append('background')
        return all_params

    def canHaveMagnetism(self) -> bool:
        """
        Checks if the current model has magnetic scattering implemented
        """
        has_mag_params = False
        if self.logic.kernel_module:
            has_mag_params = len(self.logic.kernel_module.magnetic_params) > 0
        return self.is2D and has_mag_params

    def isConstraintMultimodel(self, constraint: str) -> bool:
        """
        Check if the constraint function text contains current model name
        """
        current_model_name = self.logic.kernel_module.name
        if current_model_name in constraint:
            return False
        else:
            return True

    # ------------------------------------------------------------------
    # Naming of calculated data
    # ------------------------------------------------------------------

    def nameForFittedData(self, name: str) -> str:
        """
        Generate name for the current fit
        """
        if self.is2D:
            name += "2d"
        name = f"{self.modelName()} [{name}]"
        return name

    def nameFromData(self, fitted_data) -> str:
        """
        Return name for the dataset. Terribly impure function.
        """
        if fitted_data.name is None:
            name = self.nameForFittedData(self.logic.data.name)
            fitted_data.title = name
            fitted_data.name = name
            fitted_data.filename = name
        else:
            name = fitted_data.name
        return name

    # ------------------------------------------------------------------
    # Fitting
    # ------------------------------------------------------------------

    def prepareFitters(self, datasets: list, params_to_fit: list, constraints: list, smearer,
                       fitter: Fit | None = None, fit_id: int = 0,
                       weight_increase: int = 1) -> tuple[list[Fit], int]:
        """
        Set up one fitting problem per dataset, all using the current kernel.

        With ``fitter`` None (single and batch fits) each dataset gets a new
        fitter with ``fitter_id`` [page_id]. A simultaneous fit passes its
        shared fitter instead, which collects the problems of all its pages.
        Returns the fitters and the next free problem id.
        """
        model = self.logic.kernel_module
        fitters = []
        for data in datasets:
            fitter_single = Fit() if fitter is None else fitter
            # Potential weights added directly to data
            weighted_data = self.addWeightingToData(data)

            try:
                fitter_single.set_model(
                    model, fit_id, params_to_fit,
                    data=weighted_data,
                    constraints=constraints
                )
            except ValueError as ex:
                raise ValueError("Setting model parameters failed with: %s" % ex)

            fitter_single.set_data(
                data=weighted_data, id=fit_id, smearer=smearer,
                qmin=self.q_range_min, qmax=self.q_range_max
            )
            fitter_single.select_problem_for_fit(id=fit_id, value=1)
            fitter_single.set_weight_increase(fit_id, weight_increase)

            if fitter is None:
                # Assign id to the new fitter only
                fitter_single.fitter_id = [self.page_id]
            fit_id += 1
            fitters.append(fitter_single)

        return fitters, fit_id

    def paramDictFromResults(self, results) -> dict[str, tuple[float, float]] | None:
        """
        Given the fit results structure, pull out optimized parameters
        as {name: (value, error)}. Returns None if the fit did not converge.
        """
        pvec = [float(p) for p in results.pvec]
        if results.fitness is None or \
            not np.isfinite(results.fitness) or \
            np.any(pvec is None) or \
            not np.all(np.isfinite(pvec)):
            logger.error("Fitting did not converge!" + results.mesg)
            return None

        if results.mesg:
            logger.warning(results.mesg)

        param_list = results.param_list  # ['radius', 'radius.width']
        param_values = pvec                # array([ 0.36221662,  0.0146783 ])
        param_stderr = results.stderr      # array([ 1.71293015,  1.71294233])
        params_and_errors = list(zip(param_values, param_stderr))
        param_dict = dict(zip(param_list, params_and_errors))

        return param_dict

    # ------------------------------------------------------------------
    # Snapshots for undo/redo
    # ------------------------------------------------------------------

    def parameterDict(self, kernel_module=None) -> dict:
        """Return ``{param_name: float_value}`` for all current kernel params.

        Values are read from ``kernel_module`` (defaults to the live kernel
        module) so a pre-fit snapshot can be captured from
        ``kernel_module_copy``.
        """
        if kernel_module is None:
            kernel_module = self.logic.kernel_module
        if kernel_module is None:
            return {}
        # Use the expanded parameter dict rather than kernel_parameters:
        # vector parameters of multiplicity models are listed there under
        # their unexpanded names (e.g. "sld[n]"), which getParam rejects.
        return dict(kernel_module.params)

    def fitOptions(self) -> dict:
        """Return current fit options as a dict."""
        return {
            'q_range_min': self.q_range_min,
            'q_range_max': self.q_range_max,
            'npts': self.npts,
            'log_points': self.log_points,
            'weighting': self.weighting,
        }
