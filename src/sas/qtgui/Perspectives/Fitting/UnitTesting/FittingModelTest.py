"""
Tests for FittingModel, the Qt-free part of a fit page. No QApplication needed.
"""
import ast
import copy
import shutil
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from sasmodels.sasview_model import load_custom_model, load_standard_models

import sas.qtgui.Perspectives.Fitting.FittingCalc as fitting_calc
import sas.qtgui.Perspectives.Fitting.FittingModel as fitting_model
from sas.qtgui.Plotting.PlotterData import Data1D, Data2D

TAB_ID = 3
PAGE_ID = 200 + TAB_ID
QMIN, QMAX, NPTS = 0.0005, 0.5, 50


class RecordingFitter:
    """Stands in for BumpsFit and records the fitting problems set up on it."""
    def __init__(self):
        self.fitter_id = None
        self.problems = {}

    def set_model(self, model, id, pars=[], constraints=[], data=None):
        self.problems[id] = {"model": model, "pars": pars, "constraints": constraints}

    def set_data(self, data, id, smearer=None, qmin=None, qmax=None):
        self.problems[id].update(data=data, smearer=smearer, qmin=qmin, qmax=qmax)

    def select_problem_for_fit(self, id, value):
        self.problems[id]["selected"] = value

    def set_weight_increase(self, fit_id, weight_increase):
        self.problems[fit_id]["weight_increase"] = weight_increase


@pytest.fixture(scope="module")
def standard_models():
    return {model.name: model for model in load_standard_models()}


def make_model(standard_models, tab_id=TAB_ID):
    model = fitting_model.FittingModel(tab_id, q_range_min=QMIN, q_range_max=QMAX, npts=NPTS)
    model.models = dict(standard_models)
    return model


@pytest.fixture
def model(standard_models):
    return make_model(standard_models)


def make_data(name):
    data = Data1D(x=np.array([0.01, 0.02, 0.03]), y=np.array([1.0, 2.0, 3.0]),
                  dy=np.array([0.1, 0.2, 0.3]))
    data.name = name
    return data


def parameter_ids(table):
    return [p.id for p in table.kernel_parameters]


# ----------------------------------------------------------------------
# Boundary
# ----------------------------------------------------------------------

@pytest.mark.parametrize("module", [fitting_model, fitting_calc])
def test_module_does_not_import_qt_or_view_code(module):
    """The model side must not import Qt, GuiUtils, FittingUtilities or widgets."""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported += [node.module or ""] + [alias.name for alias in node.names]
    forbidden = ("PySide6", "GuiUtils", "FittingUtilities", "Widget")
    assert [name for name in imported if any(f in name for f in forbidden)] == []


# ----------------------------------------------------------------------
# Kernel
# ----------------------------------------------------------------------

def test_load_kernel(model):
    assert model.loadKernel("cylinder", is_plugin=False)
    assert model.logic.kernel_module.name == f"M{TAB_ID}"
    assert "radius" in parameter_ids(model.logic.model_parameters)


def test_load_kernel_missing_file_keeps_previous_kernel(model, mocker):
    model.loadKernel("cylinder", is_plugin=False)
    previous = model.logic.kernel_module

    class NoFileModel:
        name = "no_file"
        filename = None

    model.models["no_file"] = NoFileModel
    mocker.patch("sasmodels.generate.load_kernel_module", side_effect=ModuleNotFoundError("no_file"))

    assert not model.loadKernel("no_file", is_plugin=False)
    assert model.logic.kernel_module is previous


def test_load_plugin_kernel(model, tmp_path, mocker):
    """Plugins are loaded from the plugin directory; never use the user's one in a test."""
    template = Path(fitting_model.__file__).parent / "plugin_models" / "plugin_template.py"
    plugin_file = tmp_path / "plugin_template.py"
    shutil.copy(template, plugin_file)
    mocker.patch.object(fitting_model, "find_plugins_dir", return_value=str(tmp_path))
    model.models["plugin_template"] = load_custom_model(str(plugin_file))

    assert model.loadKernel("plugin_template", is_plugin=True)
    assert parameter_ids(model.logic.model_parameters) == ["m", "b"]


def test_structure_factor_with_form_factor(model):
    model.loadKernel("sphere", is_plugin=False)
    s_params, product_params = model.addStructureFactor("hardsphere")

    assert model.logic.kernel_module._model_info.composition[0] == "product"
    assert model.logic.kernel_module.name == f"M{TAB_ID}"
    assert "volfraction" in parameter_ids(s_params)
    assert "radius_effective_mode" in parameter_ids(product_params)


def test_structure_factor_drops_duplicate_volfraction(model):
    """vesicle already has a volume fraction; show it only once."""
    model.loadKernel("vesicle", is_plugin=False)
    s_params, _ = model.addStructureFactor("hardsphere")
    assert "volfraction" not in parameter_ids(s_params)


def test_structure_factor_alone(model):
    s_params, product_params = model.addStructureFactor("hardsphere")

    assert product_params is None
    assert model.logic.kernel_module.name == f"M{TAB_ID}"
    assert parameter_ids(s_params) == ["radius_effective", "volfraction"]


def test_multishell(model):
    model.loadKernel("core_multi_shell", is_plugin=False)
    assert {"sld1", "thickness1"} <= set(model.shellNamesList())
    # Snapshots use expanded shell names
    assert "sld1" in model.parameterDict()


def test_parameter_dict_reads_the_given_kernel(model):
    model.loadKernel("cylinder", is_plugin=False)
    pre_fit = copy.deepcopy(model.logic.kernel_module)
    model.logic.kernel_module.setParam("radius", 99.0)

    assert model.parameterDict()["radius"] == 99.0
    assert model.parameterDict(pre_fit)["radius"] != 99.0


# ----------------------------------------------------------------------
# Data
# ----------------------------------------------------------------------

def test_single_dataset_updates_logic_in_place(model):
    logic = model.logic
    model.loadKernel("cylinder", is_plugin=False)
    kernel = model.logic.kernel_module

    assert not model.setDatasets([make_data("a")], batch=False)
    assert model.logic is logic
    assert model.logic.kernel_module is kernel
    assert model.data_is_loaded
    assert not model.is_batch_fitting
    assert not model.is2D


def test_one_item_list_is_batch(model):
    logic = model.logic
    assert not model.setDatasets([make_data("a")], batch=True)
    assert model.logic is logic
    assert model.is_batch_fitting


def test_several_datasets_replace_logics(model):
    model.loadKernel("cylinder", is_plugin=False)

    assert model.setDatasets([make_data("a"), make_data("b")], batch=True)
    assert [logic.data.name for logic in model._logic] == ["a", "b"]
    assert all(logic.kernel_module is None for logic in model._logic)
    assert model.data.name == "a"


@pytest.mark.parametrize("is2D, log_points", [(False, True), (False, False), (True, True)])
def test_theory_page_dataset(model, is2D, log_points):
    model.is2D = is2D
    model.log_points = log_points

    model.createDefaultDataset()

    if is2D:
        assert isinstance(model.data, Data2D)
    else:
        assert len(model.data.x) == NPTS
        assert model.data.x[0] == pytest.approx(QMIN)
        assert model.data.x[-1] == pytest.approx(QMAX)
    # A theory page has no measured data: fitting stays disabled
    assert not model.data_is_loaded
    assert not model.logic.data_is_loaded


# ----------------------------------------------------------------------
# Fitting
# ----------------------------------------------------------------------

def test_single_fit(model, mocker):
    mocker.patch.object(fitting_model, "Fit", RecordingFitter)
    data = make_data("a")
    model.setDatasets([data])
    model.loadKernel("cylinder", is_plugin=False)
    smearer = object()

    fitters, next_id = model.prepareFitters([data], ["radius"], [("length", "2*radius")], smearer)

    assert next_id == 1
    assert len(fitters) == 1
    assert fitters[0].fitter_id == [PAGE_ID]
    problem = fitters[0].problems[0]
    assert problem["model"] is model.logic.kernel_module
    assert problem["pars"] == ["radius"]
    assert problem["constraints"] == [("length", "2*radius")]
    assert problem["smearer"] is smearer
    assert (problem["qmin"], problem["qmax"]) == (model.q_range_min, model.q_range_max)
    assert problem["weight_increase"] == 1
    # Weighted copy of the data (weighting 0: unit weights)
    assert problem["data"] is not data
    assert np.all(problem["data"].dy == 1.0)


def test_batch_fit_uses_given_order(model, mocker):
    mocker.patch.object(fitting_model, "Fit", RecordingFitter)
    model.setDatasets([make_data("a"), make_data("b")], batch=True)
    model.loadKernel("cylinder", is_plugin=False)
    ordered = [model._logic[1].data, model._logic[0].data]

    fitters, next_id = model.prepareFitters(ordered, ["radius"], [], None)

    assert next_id == 2
    assert fitters[0] is not fitters[1]
    assert [f.fitter_id for f in fitters] == [[PAGE_ID], [PAGE_ID]]
    assert [fitters[i].problems[i]["data"].name for i in range(2)] == ["b", "a"]
    assert all(f.problems[i]["model"] is model.logic.kernel_module for i, f in enumerate(fitters))


def test_simultaneous_fit_shares_one_fitter(standard_models):
    """Each page appends its problem to the shared fitter, continuing the problem ids."""
    pages = [make_model(standard_models, tab_id) for tab_id in (1, 2)]
    for page, name in zip(pages, ("a", "b")):
        page.setDatasets([make_data(name)])
        page.loadKernel("cylinder", is_plugin=False)
    shared = RecordingFitter()
    shared.fitter_id = "simultaneous"

    fitters, fit_id = pages[0].prepareFitters([pages[0].data], ["radius"], [], None,
                                              fitter=shared, fit_id=0, weight_increase=2)
    fitters, fit_id = pages[1].prepareFitters([pages[1].data], ["length"], [], None,
                                              fitter=fitters[0], fit_id=fit_id, weight_increase=3)

    assert fitters == [shared]
    assert fit_id == 2
    assert shared.fitter_id == "simultaneous"
    assert [shared.problems[i]["model"] for i in (0, 1)] == [p.logic.kernel_module for p in pages]
    assert [shared.problems[i]["weight_increase"] for i in (0, 1)] == [2, 3]


def test_param_dict_from_results():
    results = SimpleNamespace(pvec=[1.0, 2.0], stderr=[0.1, 0.2], param_list=["radius", "length"],
                              fitness=1.5, mesg="")
    model = fitting_model.FittingModel(TAB_ID, q_range_min=QMIN, q_range_max=QMAX, npts=NPTS)

    assert model.paramDictFromResults(results) == {"radius": (1.0, 0.1), "length": (2.0, 0.2)}

    results.fitness = np.inf
    assert model.paramDictFromResults(results) is None
