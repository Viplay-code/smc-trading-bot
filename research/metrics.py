"""research/metrics.py — Núcleo numérico compartido de métricas (Fase C1,
TARGET_ARCHITECTURE.md §4.1, adelantada por la Iniciativa D del backlog
post-Fase-B).

Extrae el cálculo que `backtest.py::metrics` y `analisis_mfe_mae.py::metrics`
duplicaban de forma casi idéntica (verificado numéricamente igual sobre los
6 campos que ambos calculan: pf/wr/exp_r/total_r/max_dd/be). Cada consumidor
sigue con su propia interfaz — este módulo NO impone guard de muestra chica
ni agrega campos que un consumidor no tenía (`freq`/`reasons`/etc. de
`backtest.py` siguen siendo responsabilidad del wrapper que los necesita,
porque dependen de columnas — `entry_time`/`reason` — que no todos los
llamadores tienen).

Gate de aceptación (Fase 1 de la infraestructura de `research/runner.py`,
2026-09-02) — CONSOLIDADO ACÁ desde `scripts/bias_campaign.py::gate_check`,
donde vivía como la única definición real del programa (cada una de las
~25 campañas ya cerradas lo importaba por alias, `gate_check =
bias_camp.gate_check`, nunca lo reimplementó). Migración de UBICACIÓN
únicamente — ni los umbrales ni la semántica cambian ni un bit respecto de
la versión que vivía en `bias_campaign.py` (ver test de equivalencia en
`research/tests/test_metrics_gate_consolidation.py`). `scripts/
bias_campaign.py` re-exporta `gate_check`/`FREQ_MIN_PER_MONTH`/
`FREQ_MAX_PER_MONTH` desde acá (mismo objeto de función, no una copia) para
que las ~25 campañas legacy sigan funcionando sin ningún cambio de código
propio — ver el wrapper de compatibilidad documentado ahí.

`backtest.py::passes()` (freq>=4, sin techo de 12/mes) sigue existiendo,
sin cambios, como el gate que usa `bot.py` en vivo — es intencionalmente
DISTINTO de `gate_check` (el de investigación, con el techo de frecuencia
de `FRAMEWORK.md`) y esta consolidación no los unifica ni lo intenta.

Diagnóstico estructurado de gates (T2 del laboratorio, 2026-10-02):
`GATE_CRITERIA` es la ÚNICA definición de los 4 criterios del gate canónico
(pf, max_dd, exp_r, freq, en ese orden fijo). `gate_check` se evalúa sobre
esa tabla conservando su semántica observable (mismo orden, mismo
cortocircuito, mismas excepciones, `None` -> `False`); `gate_diagnosis`
evalúa los 4 criterios SIN cortocircuito para informar cuáles pasan y cuáles
fallan. Es diagnóstico de `research.gate_check` únicamente — NO de
`backtest.py::passes()`. Nada de esto cambia umbrales, el runner ni el
esquema de `ExperimentResult`: el diagnóstico de una fila persistida se
deriva de sus campos `pf`/`max_dd`/`exp_r`/`freq` ya existentes
(`gate_diagnosis_from_result`).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

import pandas as pd

if TYPE_CHECKING:
    from .schema import ExperimentResult

# --------------------------------------------------------------------------- #
# Gates de FRAMEWORK.md — únicos umbrales oficiales del programa de           #
# investigación. NO confundir con backtest.py::passes() (piso freq>=4, sin    #
# techo — el gate operativo de bot.py, deliberadamente distinto).             #
# --------------------------------------------------------------------------- #
PF_MIN = 1.50
MAX_DD_MIN = -10.0
EXP_R_MIN = 0.0
FREQ_MIN_PER_MONTH = 6
FREQ_MAX_PER_MONTH = 12


def compute_core_metrics(pnl: pd.Series, risk: float, initial_equity: float = 500.0) -> dict:
    """PF, WR, ExpR, TotalR, MaxDD y conteo de break-even a partir de una
    serie de PnL en R. Sin guard de tamaño de muestra ni manejo especial de
    entrada vacía — cada llamador decide eso antes de invocar (ver
    `backtest.py::metrics`, que sí guarda, vs. `analisis_mfe_mae.py::metrics`,
    que no)."""
    pnl = pd.Series(pnl)
    total = len(pnl)
    wins = (pnl > 0).sum()
    losses = (pnl < 0).sum()
    be = (pnl == 0).sum()
    wr = round(wins / total * 100, 1)
    gp = pnl[pnl > 0].sum()
    gl = pnl[pnl < 0].abs().sum()
    pf = round(gp / gl, 3) if gl > 0 else float("inf")
    exp_r = round(pnl.mean(), 3)
    total_r = round(pnl.sum(), 2)

    eq = [initial_equity]
    for r in pnl:
        eq.append(eq[-1] * (1 + risk * r))
    eq_s = pd.Series(eq)
    max_dd = round(((eq_s - eq_s.cummax()) / eq_s.cummax()).min() * 100, 2)

    return {"pf": pf, "exp_r": exp_r, "wr": wr, "total_r": total_r,
            "max_dd": max_dd, "be": be}


def gate_check(m: dict | None) -> bool:
    """Gates de FRAMEWORK.md, literales — NO backtest.py::passes() (su piso
    freq>=4 no aplica el techo de 12/mes que sí exige FRAMEWORK.md).

    Migrado desde `scripts/bias_campaign.py` (Fase 1 de la infraestructura
    de `research/runner.py`) SIN CAMBIAR ni el umbral ni la semántica — es
    literalmente la misma expresión booleana, solo movida de archivo. Sigue
    aceptando el mismo `dict` de métricas que produce `backtest.py::metrics`/
    `compute_core_metrics` (claves `pf`/`max_dd`/`exp_r`/`freq`), y sigue
    devolviendo `False` (no lanza) ante `m is None` — mismo contrato que
    antes, para no romper ningún llamador legacy que dependa de ese
    comportamiento con muestras insuficientes (`backtest.metrics()` devuelve
    `None` si `n_trades<5`).

    T2 (2026-10-02): evaluado sobre `GATE_CRITERIA` con `all(...)` sobre un
    generador — misma semántica observable que la expresión `and` original:
    mismo orden (pf, max_dd, exp_r, freq), cortocircuito en el primer
    criterio que falla (una clave posterior ausente NO se consulta), mismas
    excepciones (`KeyError` por clave ausente, `TypeError` por `None` en un
    criterio alcanzado), mismo resultado `bool` nativo."""
    if m is None:
        return False
    return all(c.predicate(m[c.metric_key]) for c in GATE_CRITERIA)


# --------------------------------------------------------------------------- #
# Criterios del gate canónico — fuente única (T2).                           #
#                                                                              #
# Cada predicado conserva el orden de operandos de la expresión original     #
# (`valor >= UMBRAL`, `MIN <= valor <= MAX`) y lee las constantes del módulo #
# en el momento de evaluar, igual que la expresión original. La regla        #
# textual también se deriva de esas constantes al consultarla, de modo que   #
# predicado y regla nunca pueden divergir.                                   #
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class GateCriterion:
    """Un criterio del gate canónico. `predicate` recibe el valor de la
    métrica `metric_key` y devuelve el resultado crudo de la comparación
    (su veracidad decide PASS/FAIL); `rule` es su forma textual, derivada
    de las constantes del módulo."""
    name: str
    metric_key: str
    predicate: Callable[[Any], Any]
    render_rule: Callable[[], str]

    @property
    def rule(self) -> str:
        return self.render_rule()


GATE_CRITERIA: tuple[GateCriterion, ...] = (
    GateCriterion(
        name="pf", metric_key="pf",
        predicate=lambda v: v >= PF_MIN,
        render_rule=lambda: f"pf >= {PF_MIN}",
    ),
    GateCriterion(
        name="max_dd", metric_key="max_dd",
        predicate=lambda v: v >= MAX_DD_MIN,
        render_rule=lambda: f"max_dd >= {MAX_DD_MIN}",
    ),
    GateCriterion(
        name="exp_r", metric_key="exp_r",
        predicate=lambda v: v > EXP_R_MIN,
        render_rule=lambda: f"exp_r > {EXP_R_MIN}",
    ),
    GateCriterion(
        name="freq", metric_key="freq",
        predicate=lambda v: FREQ_MIN_PER_MONTH <= v <= FREQ_MAX_PER_MONTH,
        render_rule=lambda: f"{FREQ_MIN_PER_MONTH} <= freq <= {FREQ_MAX_PER_MONTH}",
    ),
)


# --------------------------------------------------------------------------- #
# Diagnóstico estructurado (T2).                                             #
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class GateCriterionResult:
    """Resultado de UN criterio: el valor evaluado tal cual venía (sin
    redondear), la regla aplicada y si pasó."""
    name: str
    value: Any
    rule: str
    passed: bool


@dataclass(frozen=True)
class GateDiagnosis:
    """Diagnóstico completo del gate canónico para un `dict` de métricas.

    `evaluable` es `False` solo cuando no hay métricas (`m is None`); en ese
    caso `passed` es `False` y `criteria` está vacío — no se atribuye
    ninguna causa adicional.

    Relación con `gate_check(m)`, por casos:

    - `m is None`: ambas funciones devuelven `False` (`gate_check(None)` y
      `passed`), pero el diagnóstico es `evaluable=False`: no hay métricas
      que evaluar, no es un FAIL atribuible a ningún criterio.
    - `m` con las 4 métricas presentes, ninguna en `None` y todas con
      valores comparables por sus predicados (que la comparación con el
      umbral no lance y su resultado admita `bool()`): `evaluable=True` y
      `passed` coincide con `gate_check(m)`.

    Fuera de esos dos casos ambas funciones pueden divergir, porque
    `gate_check` evalúa con cortocircuito y `gate_diagnosis` evalúa los 4
    criterios: `gate_diagnosis` lanza siempre (`KeyError` por clave
    ausente, con precedencia sobre `TypeError` por métrica en `None`, o la
    excepción que produzca un valor incompatible con la comparación),
    mientras que `gate_check` solo lanza si su cortocircuito alcanza el
    criterio corrupto o incompatible y, si un criterio previo ya falló,
    devuelve `False`.
    """
    evaluable: bool
    passed: bool
    criteria: tuple[GateCriterionResult, ...]

    @property
    def failed(self) -> tuple[str, ...]:
        """Nombres de los criterios que fallaron, en el orden de `GATE_CRITERIA`."""
        return tuple(c.name for c in self.criteria if not c.passed)

    @property
    def passing(self) -> tuple[str, ...]:
        """Nombres de los criterios que pasaron, en el orden de `GATE_CRITERIA`."""
        return tuple(c.name for c in self.criteria if c.passed)


def gate_diagnosis(m: dict | None) -> GateDiagnosis:
    """Evalúa los 4 criterios de `GATE_CRITERIA` SIN cortocircuito.

    `m is None` -> no evaluable (`passed=False`, `criteria=()`). Datos
    corruptos fallan de forma explícita antes de evaluar nada, nunca se
    convierten en PASS/FAIL: clave ausente -> `KeyError`; métrica `None` ->
    `TypeError` (los mismos tipos que lanzaría `gate_check`, pero nombrando
    TODOS los criterios afectados, no solo el primero alcanzado)."""
    if m is None:
        return GateDiagnosis(evaluable=False, passed=False, criteria=())

    missing = [c.metric_key for c in GATE_CRITERIA if c.metric_key not in m]
    if missing:
        raise KeyError(f"gate_diagnosis: faltan métricas requeridas por el gate canónico: {missing!r}")
    none_valued = [c.metric_key for c in GATE_CRITERIA if m[c.metric_key] is None]
    if none_valued:
        raise TypeError(
            f"gate_diagnosis: métricas en None, no evaluables por el gate canónico: {none_valued!r}"
        )

    criteria = tuple(
        GateCriterionResult(
            name=c.name, value=m[c.metric_key], rule=c.rule,
            passed=bool(c.predicate(m[c.metric_key])),
        )
        for c in GATE_CRITERIA
    )
    return GateDiagnosis(
        evaluable=True, passed=all(c.passed for c in criteria), criteria=criteria,
    )


def gate_diagnosis_from_result(r: "ExperimentResult") -> GateDiagnosis:
    """Diagnóstico de una fila `ExperimentResult` derivado de sus campos de
    métrica (`pf`/`max_dd`/`exp_r`/`freq`) — NUNCA de `r.gate_pass`.

    Los 4 en `None` es exactamente lo que produce
    `ExperimentResult.from_metrics(metrics=None)`, así que equivale a
    `gate_diagnosis(None)` (no evaluable). Una mezcla de `None` y valores
    no corresponde a ningún resultado válido y se rechaza con `ValueError`.
    Para resultados válidos: `gate_diagnosis_from_result(r).passed ==
    r.gate_pass`."""
    values = {c.metric_key: getattr(r, c.metric_key) for c in GATE_CRITERIA}
    if all(v is None for v in values.values()):
        return gate_diagnosis(None)
    none_valued = [k for k, v in values.items() if v is None]
    if none_valued:
        raise ValueError(
            f"gate_diagnosis_from_result: resultado inconsistente — métricas en None "
            f"{none_valued!r} junto a métricas con valor; no corresponde a ningún "
            f"ExperimentResult válido."
        )
    return gate_diagnosis(values)
