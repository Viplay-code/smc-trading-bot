"""Tests del diagnóstico estructurado del gate canónico (T2).

Cubre: invariancia `gate_diagnosis(m).passed == gate_check(m)`, aislamiento
de cada criterio, casos no evaluables y corruptos, conservación exacta de la
semántica de `gate_check` (cortocircuito incluido), derivación de umbrales
desde las constantes, diagnóstico desde `ExperimentResult`, separación
respecto de `backtest.passes` y que runner/expansión/esquema no cambian.

Ejecutar:
    pytest research/tests/test_gate_diagnosis.py -v
"""
from __future__ import annotations

import ast
import dataclasses
import inspect
import itertools
import math
import re
import sys

import numpy as np
import pytest

sys.path.insert(0, ".")
import research
import research.metrics as metrics_mod
from research import (
    GATE_CRITERIA,
    ExperimentResult,
    GateDiagnosis,
    gate_check,
    gate_diagnosis,
    gate_diagnosis_from_result,
)


def _m(**overrides) -> dict:
    """Métricas que pasan los 4 criterios, con overrides puntuales."""
    values = {"pf": 2.0, "max_dd": -5.0, "exp_r": 0.1, "freq": 9.0}
    values.update(overrides)
    return values


def _result(metrics: dict | None, gate_pass: bool | None) -> ExperimentResult:
    return ExperimentResult.from_metrics(
        experiment_name="test_gate_diagnosis", asset="BTCUSDT", period=2022,
        period_role="train", bias="A_ema200_neutral", trigger="T1_ema_cross",
        entry="C_market_close", session="control_8h", management="V3-A",
        n_entries=10, n_trades=10 if metrics is not None else 3,
        metrics=metrics, gate_pass=gate_pass,
    )


# Batería: límites exactos (>=, >, <=), justo fuera de cada límite, NaN, inf
# y tipos numpy — mismos casos límite que test_metrics_gate_consolidation.
_BATERIA = [
    _m(pf=1.50, max_dd=-10.0, exp_r=0.001, freq=6),
    _m(pf=1.50, max_dd=-10.0, exp_r=0.001, freq=12),
    _m(pf=1.4999),
    _m(max_dd=-10.0001),
    _m(exp_r=0.0),
    _m(freq=5.999),
    _m(freq=12.001),
    _m(),
    _m(pf=0.8, max_dd=-15.0, exp_r=-0.1, freq=20.0),
    _m(pf=float("inf")),
    _m(pf=float("nan")),
    _m(max_dd=float("nan")),
    _m(exp_r=float("nan")),
    _m(freq=float("nan")),
    _m(exp_r=float("inf")),
    _m(pf=np.float64(1.5), max_dd=np.float64(-10.0), exp_r=np.float64(0.0), freq=np.float64(12.0)),
    _m(pf=np.float64(1.2), freq=np.float64(4.0)),
]


# --------------------------------------------------------------------------- #
# 1. Invariancia                                                              #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("m", _BATERIA)
def test_invariancia_diagnosis_passed_igual_a_gate_check(m):
    d = gate_diagnosis(m)
    assert d.passed == gate_check(m)
    assert type(d.passed) is bool
    assert d.evaluable is True
    assert d.passed == (d.failed == ())


# --------------------------------------------------------------------------- #
# 2-4. Criterios aislados, todos pasan, todos fallan                         #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("m, criterio", [
    (_m(pf=1.4999), "pf"),
    (_m(max_dd=-10.0001), "max_dd"),
    (_m(exp_r=0.0), "exp_r"),
    (_m(freq=5.999), "freq"),
    (_m(freq=12.001), "freq"),
])
def test_criterio_aislado_falla_solo_ese(m, criterio):
    d = gate_diagnosis(m)
    assert d.passed is False
    assert gate_check(m) is False
    assert d.failed == (criterio,)
    assert d.passing == tuple(c.name for c in GATE_CRITERIA if c.name != criterio)


def test_todos_pasan():
    d = gate_diagnosis(_m())
    assert d.passed is True
    assert d.failed == ()
    assert d.passing == ("pf", "max_dd", "exp_r", "freq")
    assert [c.name for c in d.criteria] == ["pf", "max_dd", "exp_r", "freq"]


def test_todos_fallan_y_se_evaluan_sin_cortocircuito():
    m = _m(pf=0.8, max_dd=-15.0, exp_r=-0.1, freq=20.0)
    d = gate_diagnosis(m)
    assert d.passed is False
    assert d.failed == ("pf", "max_dd", "exp_r", "freq")
    assert d.passing == ()
    assert [c.value for c in d.criteria] == [0.8, -15.0, -0.1, 20.0]


def test_limites_exactos_pasan():
    d = gate_diagnosis(_m(pf=1.50, max_dd=-10.0, exp_r=0.001, freq=6))
    assert d.passed is True
    d = gate_diagnosis(_m(freq=12))
    assert d.passed is True


# --------------------------------------------------------------------------- #
# 5. m=None — no evaluable, sin causa inventada                              #
# --------------------------------------------------------------------------- #
def test_m_none_no_evaluable():
    d = gate_diagnosis(None)
    assert d == GateDiagnosis(evaluable=False, passed=False, criteria=())
    assert d.failed == ()
    assert d.passing == ()
    assert gate_check(None) is False


# --------------------------------------------------------------------------- #
# 6-7. NaN e inf                                                              #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("clave", ["pf", "max_dd", "exp_r", "freq"])
def test_nan_falla_el_criterio_como_en_gate_check(clave):
    m = _m(**{clave: float("nan")})
    d = gate_diagnosis(m)
    assert d.failed == (clave,)
    assert gate_check(m) is False
    assert math.isnan(next(c.value for c in d.criteria if c.name == clave))


def test_inf_en_pf_pasa_como_en_gate_check():
    m = _m(pf=float("inf"))
    assert gate_diagnosis(m).passed is True
    assert gate_check(m) is True


def test_inf_en_freq_falla_el_techo():
    m = _m(freq=float("inf"))
    assert gate_diagnosis(m).failed == ("freq",)
    assert gate_check(m) is False


# --------------------------------------------------------------------------- #
# 8-9. Datos corruptos — error explícito, nunca PASS/FAIL silencioso          #
# --------------------------------------------------------------------------- #
def test_clave_ausente_error_explicito_nombrando_todas():
    m = _m()
    del m["exp_r"]
    del m["freq"]
    with pytest.raises(KeyError, match=r"\['exp_r', 'freq'\]"):
        gate_diagnosis(m)


def test_clave_ausente_aunque_un_criterio_previo_falle():
    m = _m(pf=1.0)
    del m["freq"]
    with pytest.raises(KeyError, match="freq"):
        gate_diagnosis(m)


def test_valor_none_error_explicito():
    with pytest.raises(TypeError, match=r"\['max_dd'\]"):
        gate_diagnosis(_m(max_dd=None))
    with pytest.raises(TypeError, match=r"\['pf', 'freq'\]"):
        gate_diagnosis(_m(pf=None, freq=None))


# --------------------------------------------------------------------------- #
# 10. gate_check conserva su cortocircuito y sus excepciones                 #
# --------------------------------------------------------------------------- #
def test_gate_check_cortocircuito_pf_falla_y_clave_posterior_ausente():
    m = {"pf": 1.0, "max_dd": -1.0, "exp_r": 0.1}
    assert gate_check(m) is False


def test_gate_check_pf_pasa_y_clave_posterior_ausente_keyerror():
    m = {"pf": 2.0, "max_dd": -1.0, "exp_r": 0.1}
    with pytest.raises(KeyError, match="freq"):
        gate_check(m)


def test_gate_check_none_en_criterio_alcanzado_typeerror():
    with pytest.raises(TypeError):
        gate_check(_m(pf=None))
    # None en un criterio NO alcanzado (cortocircuito previo) no se evalúa.
    assert gate_check(_m(pf=1.0, freq=None)) is False


def test_gate_check_devuelve_bool_nativo():
    assert type(gate_check(_m(pf=np.float64(2.0)))) is bool
    assert type(gate_check(_m(pf=np.float64(1.0)))) is bool


def test_gate_check_equivale_a_la_formula_literal_anterior():
    def literal(m):
        if m is None:
            return False
        return bool(
            m["pf"] >= 1.50
            and m["max_dd"] >= -10
            and m["exp_r"] > 0
            and 6 <= m["freq"] <= 12
        )
    for m in _BATERIA + [None]:
        assert gate_check(m) == literal(m)


# --------------------------------------------------------------------------- #
# 11. Identidad existente                                                     #
# --------------------------------------------------------------------------- #
def test_identidad_cadena_de_reexports():
    import scripts.bias_campaign as bias_camp
    assert research.gate_check is metrics_mod.gate_check is bias_camp.gate_check


# --------------------------------------------------------------------------- #
# 12. Umbrales derivados de las constantes, sin literales nuevos             #
# --------------------------------------------------------------------------- #
def test_umbrales_sin_cambios():
    assert (research.PF_MIN, research.MAX_DD_MIN, research.EXP_R_MIN,
            research.FREQ_MIN_PER_MONTH, research.FREQ_MAX_PER_MONTH) == (1.50, -10.0, 0.0, 6, 12)


def test_tabla_orden_y_reglas_derivadas_de_constantes():
    assert [(c.name, c.metric_key) for c in GATE_CRITERIA] == [
        ("pf", "pf"), ("max_dd", "max_dd"), ("exp_r", "exp_r"), ("freq", "freq"),
    ]
    assert [c.rule for c in GATE_CRITERIA] == [
        f"pf >= {metrics_mod.PF_MIN}",
        f"max_dd >= {metrics_mod.MAX_DD_MIN}",
        f"exp_r > {metrics_mod.EXP_R_MIN}",
        f"{metrics_mod.FREQ_MIN_PER_MONTH} <= freq <= {metrics_mod.FREQ_MAX_PER_MONTH}",
    ]
    d = gate_diagnosis(_m())
    assert [c.rule for c in d.criteria] == [c.rule for c in GATE_CRITERIA]


def test_sin_literales_numericos_en_la_logica_del_gate():
    """Ningún literal numérico en la tabla ni en las funciones del gate: los
    umbrales solo existen como constantes del módulo."""
    tree = ast.parse(inspect.getsource(metrics_mod))
    nodos = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in (
            "gate_check", "gate_diagnosis", "gate_diagnosis_from_result",
        ):
            nodos.append(node)
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == "GATE_CRITERIA":
            nodos.append(node)
    assert len(nodos) == 4
    numericos = [
        n.value for nodo in nodos for n in ast.walk(nodo)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float))
        and not isinstance(n.value, bool)
    ]
    assert numericos == []


def test_predicados_y_reglas_leen_las_constantes_al_evaluar(monkeypatch):
    m = _m(pf=1.8)
    assert gate_check(m) is True
    monkeypatch.setattr(metrics_mod, "PF_MIN", 2.0)
    assert gate_check(m) is False
    assert gate_diagnosis(m).failed == ("pf",)
    assert GATE_CRITERIA[0].rule == "pf >= 2.0"


# --------------------------------------------------------------------------- #
# 13-14. Diagnóstico desde ExperimentResult                                  #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("m", _BATERIA)
def test_from_result_coincide_con_gate_pass(m):
    r = _result(m, gate_pass=gate_check(m))
    d = gate_diagnosis_from_result(r)
    assert d.passed == r.gate_pass
    assert d.failed == gate_diagnosis(m).failed


def test_from_result_no_usa_gate_pass():
    m = _m(freq=20.0)
    r = _result(m, gate_pass=True)  # gate_pass deliberadamente incoherente
    d = gate_diagnosis_from_result(r)
    assert d.passed is False
    assert d.failed == ("freq",)


def test_from_result_sin_metricas_no_evaluable():
    r = _result(None, gate_pass=gate_check(None))
    d = gate_diagnosis_from_result(r)
    assert d == gate_diagnosis(None)
    assert d.passed == r.gate_pass


def test_from_result_metricas_mezcladas_rechaza():
    r = _result(_m(), gate_pass=True)
    import dataclasses
    corrupto = dataclasses.replace(r, freq=None)
    with pytest.raises(ValueError, match="freq"):
        gate_diagnosis_from_result(corrupto)


@pytest.mark.parametrize("path", [
    "donchian_breakout_baseline_results.csv",
    "donchian_breakout_management_results.csv",
    "donchian_breakout_n_hypothesis_results.csv",
    "research_engine_v3a_t1_results.csv",
])
def test_from_result_coincide_con_gate_pass_en_artifacts_canonicos(path):
    from research.persistence import read_experiment_results_csv
    results = read_experiment_results_csv(path)
    assert results
    for r in results:
        assert gate_diagnosis_from_result(r).passed == r.gate_pass


# --------------------------------------------------------------------------- #
# 15. Separación respecto de backtest.passes                                 #
# --------------------------------------------------------------------------- #
def test_freq_5_falla_canonico_aunque_backtest_passes_la_acepte():
    import backtest
    m = _m(freq=5)
    assert backtest.passes(m) is True
    assert gate_check(m) is False
    assert gate_diagnosis(m).failed == ("freq",)


# --------------------------------------------------------------------------- #
# 16. Runner, expansión y esquema canónico no cambian                        #
# --------------------------------------------------------------------------- #
def test_runner_sigue_aplicando_gate_check_sin_diagnostico():
    from research import runner
    src = inspect.getsource(runner.run)
    assert "gate_pass = research.gate_check(m)" in src
    assert "gate_diagnosis" not in inspect.getsource(runner)


def test_esquema_canonico_de_resultados_sin_cambios():
    from research.persistence import EXPERIMENT_RESULT_COLUMNS
    assert EXPERIMENT_RESULT_COLUMNS == (
        "experiment_name", "asset", "period", "period_role", "bias", "trigger",
        "entry", "session", "management", "n_entries", "n_trades", "pf", "wr",
        "exp_r", "total_r", "max_dd", "freq", "gate_pass", "contract_hash",
        "dataset_version", "pipeline_version", "engine_version",
    )


def test_gates_declarados_por_contratos_siguen_siendo_los_canonicos():
    from research import runner
    from research.experiment import ExperimentSpec, expand_experiment_spec
    spec = ExperimentSpec(
        name="t2_gates", assets=["BTCUSDT"], years={"train": 2022},
        bias=["A_ema200_neutral"], triggers=["T1_ema_cross"], entries=["C_market_close"],
        managements=["V3-A"], sessions=["control_8h"],
        parameters={"atr_mult": [1.5], "atr_period": [14], "max_hold": [20],
                    "risk": [0.005], "cost_per_trade": [0.0009]},
        independent_variable="trigger",
    )
    contracts = expand_experiment_spec(spec)
    assert len(contracts) == 1
    assert contracts[0]["gates"] == {
        "pf_min": 1.50, "max_dd_min": -10.0, "exp_r_min": 0.0, "freq_min": 6, "freq_max": 12,
    }
    runner.validate_contract(contracts[0])


# =========================================================================== #
# 17-21. Cierre de las reservas de la auditoría de T2 (I1, M2-M5, semántica) #
# =========================================================================== #
_CLAVES = ("pf", "max_dd", "exp_r", "freq")

# Valor que hace fallar SOLO ese criterio partiendo de _m().
_FALLA = {"pf": 1.0, "max_dd": -15.0, "exp_r": -0.1, "freq": 20.0}

# Reglas oficiales escritas a mano — NO derivadas de las constantes (a
# diferencia de test_tabla_orden_y_reglas_derivadas_de_constantes).
_REGLAS_OFICIALES = ["pf >= 1.5", "max_dd >= -10.0", "exp_r > 0.0", "6 <= freq <= 12"]


def _gate_check_literal(m):
    """Oráculo independiente: transcripción literal de la expresión de
    `gate_check` anterior a T2, con los umbrales escritos a mano (no lee
    `research.metrics`). Conserva el `and` encadenado original, así que
    reproduce también su orden, cortocircuito y excepciones."""
    if m is None:
        return False
    return bool(
        m["pf"] >= 1.50
        and m["max_dd"] >= -10
        and m["exp_r"] > 0
        and 6 <= m["freq"] <= 12
    )


def _outcome(fn, m):
    """("ok", resultado) o ("exc", tipo de excepción): permite comparar
    resultado Y excepción de `gate_check` contra el oráculo."""
    try:
        return ("ok", fn(m))
    except Exception as e:  # noqa: BLE001 — se compara el tipo
        return ("exc", type(e))


def _corromper(m, clave, tipo):
    if tipo == "ausente":
        del m[clave]
    else:
        m[clave] = None
    return m


# --------------------------------------------------------------------------- #
# 17. I1 — predicados y reglas leen las constantes vigentes (4 criterios)    #
# --------------------------------------------------------------------------- #
def test_reglas_oficiales_contra_strings_literales():
    assert [c.rule for c in GATE_CRITERIA] == _REGLAS_OFICIALES
    assert [c.rule for c in gate_diagnosis(_m()).criteria] == _REGLAS_OFICIALES


# (constante, índice del criterio, valor nuevo, métricas que pasan con el
#  umbral oficial y fallan con el nuevo, regla esperada escrita a mano)
_UMBRALES_DINAMICOS = [
    ("PF_MIN", 0, 2.0, _m(pf=1.8), "pf >= 2.0"),
    ("MAX_DD_MIN", 1, -5.0, _m(max_dd=-7.0), "max_dd >= -5.0"),
    ("EXP_R_MIN", 2, 0.5, _m(exp_r=0.1), "exp_r > 0.5"),
    ("FREQ_MIN_PER_MONTH", 3, 8, _m(freq=7.0), "8 <= freq <= 12"),
    ("FREQ_MAX_PER_MONTH", 3, 10, _m(freq=11.0), "6 <= freq <= 10"),
]


@pytest.mark.parametrize(
    "const, idx, nuevo, m, regla", _UMBRALES_DINAMICOS,
    ids=[p[0] for p in _UMBRALES_DINAMICOS],
)
def test_umbral_dinamico_predicado_y_regla(monkeypatch, const, idx, nuevo, m, regla):
    """Un umbral capturado al importar (literal, string de regla fijo o
    argumento por defecto del lambda) no reaccionaría al cambio de la
    constante y haría fallar esta prueba."""
    nombre = GATE_CRITERIA[idx].name
    assert gate_check(m) is True
    assert gate_diagnosis(m).failed == ()
    assert GATE_CRITERIA[idx].rule == _REGLAS_OFICIALES[idx]

    monkeypatch.setattr(metrics_mod, const, nuevo)

    # Predicado: lee la constante vigente, en gate_check y en gate_diagnosis.
    assert gate_check(m) is False
    d = gate_diagnosis(m)
    assert d.passed is False
    assert d.failed == (nombre,)
    # Regla: refleja la constante vigente, en la tabla y en el diagnóstico.
    assert GATE_CRITERIA[idx].rule == regla
    assert d.criteria[idx].rule == regla
    # El resto de las reglas no cambia.
    assert [c.rule for i, c in enumerate(d.criteria) if i != idx] == [
        r for i, r in enumerate(_REGLAS_OFICIALES) if i != idx
    ]


def test_predicados_y_reglas_sin_argumentos_por_defecto():
    """Detección estructural directa de umbrales capturados como argumento
    por defecto (`lambda v, t=MAX_DD_MIN: v >= t`), que la prueba AST de
    literales numéricos no ve."""
    for c in GATE_CRITERIA:
        for fn in (c.predicate, c.render_rule):
            assert getattr(fn, "__defaults__", None) is None, c.name
            assert getattr(fn, "__kwdefaults__", None) is None, c.name


# --------------------------------------------------------------------------- #
# 18. M2/M3 — infinitos contra oráculo literal; tipos y valores sin conversión #
# --------------------------------------------------------------------------- #
_INFINITOS = [(k, float("-inf"), False) for k in _CLAVES] + [
    ("pf", float("inf"), True),
    ("max_dd", float("inf"), True),
    ("exp_r", float("inf"), True),
    ("freq", float("inf"), False),
]


@pytest.mark.parametrize(
    "clave, valor, esperado", _INFINITOS,
    ids=[f"{k}={v}" for k, v, _ in _INFINITOS],
)
def test_infinitos_contra_oraculo_literal(clave, valor, esperado):
    m = _m(**{clave: valor})
    assert _gate_check_literal(m) is esperado
    assert gate_check(m) is esperado
    d = gate_diagnosis(m)
    assert d.passed is esperado
    assert d.failed == (() if esperado else (clave,))


@pytest.mark.parametrize("m", [
    _m(pf=np.float64(2.0), max_dd=np.float64(-5.0), exp_r=np.float64(0.1), freq=np.float64(9.0)),
    _m(pf=np.float64(1.0), max_dd=np.float64(-15.0), exp_r=np.float64(-0.1), freq=np.float64(20.0)),
], ids=["todos_pasan", "todos_fallan"])
def test_tipos_y_valores_por_criterio_con_numpy(m):
    # Precondición: con np.float64 el predicado crudo devuelve np.bool_, así
    # que `type(c.passed) is bool` exige la conversión explícita.
    assert type(GATE_CRITERIA[0].predicate(m["pf"])) is np.bool_
    d = gate_diagnosis(m)
    assert type(d.passed) is bool
    assert len(d.criteria) == len(GATE_CRITERIA)
    for c, gc in zip(d.criteria, GATE_CRITERIA):
        assert type(c.passed) is bool
        assert c.value is m[gc.metric_key]
        assert type(c.value) is np.float64


def test_from_result_conserva_valores_sin_conversion():
    m = _m(pf=np.float64(1.2), max_dd=np.float64(-5.0), exp_r=np.float64(0.1), freq=np.float64(9.0))
    r = _result(m, gate_pass=gate_check(m))
    d = gate_diagnosis_from_result(r)
    assert d.failed == ("pf",)
    for c, gc in zip(d.criteria, GATE_CRITERIA):
        assert type(c.passed) is bool
        assert c.value is getattr(r, gc.metric_key)


# --------------------------------------------------------------------------- #
# 19. M5 — ExperimentResult con mezclas de None y valores                    #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("clave", _CLAVES)
def test_from_result_una_metrica_en_none_rechaza(clave):
    r = dataclasses.replace(_result(_m(), gate_pass=True), **{clave: None})
    with pytest.raises(ValueError, match=re.escape(repr([clave]))):
        gate_diagnosis_from_result(r)


@pytest.mark.parametrize("con_valor", _CLAVES)
def test_from_result_tres_metricas_en_none_rechaza(con_valor):
    nones = [k for k in _CLAVES if k != con_valor]
    r = dataclasses.replace(_result(_m(), gate_pass=True), **{k: None for k in nones})
    with pytest.raises(ValueError, match=re.escape(repr(nones))):
        gate_diagnosis_from_result(r)


# --------------------------------------------------------------------------- #
# 20. Semántica: precedencia en gate_diagnosis; orden, cortocircuito y        #
#     excepciones de gate_check en las 4 posiciones                           #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("ausente, en_none", [
    (a, n) for a in _CLAVES for n in _CLAVES if a != n
])
def test_diagnosis_clave_ausente_precede_a_none(ausente, en_none):
    m = _m(**{en_none: None})
    del m[ausente]
    with pytest.raises(KeyError, match=re.escape(repr([ausente]))):
        gate_diagnosis(m)


@pytest.mark.parametrize("tipo, exc", [("ausente", KeyError), ("none", TypeError)])
@pytest.mark.parametrize("idx", range(4))
def test_gate_check_corrupcion_alcanzada_lanza_como_el_oraculo(idx, tipo, exc):
    """Criterios previos pasan -> el corrupto se alcanza y lanza."""
    clave = _CLAVES[idx]
    m = _corromper(_m(), clave, tipo)
    with pytest.raises(exc) as info:
        gate_check(m)
    if exc is KeyError:
        assert info.value.args == (clave,)
    assert _outcome(_gate_check_literal, m) == ("exc", exc)


@pytest.mark.parametrize("tipo", ["ausente", "none"])
@pytest.mark.parametrize("previo, idx", [
    (p, i) for i in range(4) for p in range(i)
])
def test_gate_check_corrupcion_no_alcanzada_por_cortocircuito(previo, idx, tipo):
    """Un criterio previo falla -> el corrupto no se consulta: gate_check
    devuelve False como el oráculo; gate_diagnosis, en cambio, lanza (ver
    docstring de GateDiagnosis)."""
    m = _corromper(_m(**{_CLAVES[previo]: _FALLA[_CLAVES[previo]]}), _CLAVES[idx], tipo)
    assert gate_check(m) is False
    assert _outcome(_gate_check_literal, m) == ("ok", False)
    with pytest.raises(KeyError if tipo == "ausente" else TypeError):
        gate_diagnosis(m)


@pytest.mark.parametrize("i, j", [(i, j) for i in range(4) for j in range(i + 1, 4)])
def test_gate_check_orden_primera_corrupcion_alcanzada(i, j):
    """Dos corrupciones: decide la que aparece primero en el orden pf,
    max_dd, exp_r, freq."""
    m = _m()
    m[_CLAVES[i]] = None
    del m[_CLAVES[j]]
    assert _outcome(gate_check, m) == _outcome(_gate_check_literal, m) == ("exc", TypeError)

    m = _m()
    del m[_CLAVES[i]]
    m[_CLAVES[j]] = None
    assert _outcome(gate_check, m) == _outcome(_gate_check_literal, m) == ("exc", KeyError)


_COMBINACIONES = list(itertools.product((False, True), repeat=4))


@pytest.mark.parametrize(
    "fallan", _COMBINACIONES,
    ids=["".join("F" if f else "p" for f in c) for c in _COMBINACIONES],
)
def test_todas_las_combinaciones_de_fallo_contra_oraculo(fallan):
    m = _m(**{k: _FALLA[k] for k, f in zip(_CLAVES, fallan) if f})
    esperado = not any(fallan)
    assert _gate_check_literal(m) is esperado
    assert gate_check(m) is esperado
    d = gate_diagnosis(m)
    assert d.passed is esperado
    assert d.failed == tuple(k for k, f in zip(_CLAVES, fallan) if f)
    assert d.passing == tuple(k for k, f in zip(_CLAVES, fallan) if not f)


# --------------------------------------------------------------------------- #
# 21. Separación respecto de backtest.passes — también en el techo de freq   #
# --------------------------------------------------------------------------- #
def test_freq_13_falla_canonico_aunque_backtest_passes_la_acepte():
    import backtest
    m = _m(freq=13)
    assert backtest.passes(m) is True
    assert gate_check(m) is False
    assert gate_diagnosis(m).failed == ("freq",)
