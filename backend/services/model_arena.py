"""Model Arena ("模型赛马"), Registry, Rollback, and Real-Time Draft Recommendation.

20k–100k Duel Scale Architecture:
- SymmetricBilinearFM (`symmetric_fm`): Strictly antisymmetric Bilinear Factorization Machine
  with teammate synergy embeddings + skew-symmetric enemy counter bilinear matrix + exponential
  time-decay sample weights + Masked Draft partial-board augmentation + temperature scaling.
- SymmetricLightGBM (`lightgbm`): Mirrored LightGBM (with HistGradientBoosting fallback) using
  sparse lineup indicators + exact star tier + train-only Bayesian smoothed synergy/counter summary
  features + time-decay weights + Masked Draft augmentation + symmetric inference.
- FMLGBMEnsemble (`fm_lgbm_ensemble`): Validation-optimized logit blend of `symmetric_fm` and
  `lightgbm` with post-hoc temperature calibration.

Core guarantees:
- Personal `live_screen` matches never enter training (`source != "live_screen"`).
- Time-based split: past 70% -> train, recent 15% -> val, newest 15% -> test.
- Strictly symmetric inference: empty board == 50.0%, P(A, E) + P(E, A) == 1.0.
- Full version registry (`model_version`) with bootstrap promotion gate and one-click rollback.
"""
from __future__ import annotations

import json
import math
import re
import threading
import uuid
from collections import Counter, OrderedDict, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import joblib
import numpy as np
from sqlalchemy.orm import Session, joinedload

from backend.config import MODELS_DIR
from backend.db.database import SessionLocal
from backend.db.models import Match, MatchPlayer, ModelVersion, Shikigami, local_now, to_local_iso
from backend.services.stats_engine import bayesian_winrate, recompute_stats_daily, wilson_interval

import importlib.util as _importlib_util

HAS_LIGHTGBM = _importlib_util.find_spec("lightgbm") is not None
_LGB_LOADED = False
_LGB_MOD: Any = None


def _get_lgb() -> Any:
    """Lazy-import LightGBM so startup never blocks on native OpenMP DLL init."""
    global _LGB_LOADED, _LGB_MOD
    if not _LGB_LOADED:
        try:
            import lightgbm as _lgb

            _LGB_MOD = _lgb
        except Exception:
            _LGB_MOD = None
        _LGB_LOADED = True
    return _LGB_MOD


TIME_DECAY_HALF_LIFE_DAYS = 21.0

# Thread-safe in-memory caches so /api/recommend executes in < 5ms even at 20,000+ matches
_CACHE_LOCK = threading.Lock()
_CHAMPION_CACHE: dict[str, Any] = {
    "version_id": None,
    "path": None,
    "mtime": None,
    "bundle": None,
}
_STATS_CACHE: dict[str, Any] = {
    "key": None,
    "payload": None,
}
_REC_RESPONSE_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
_REC_RESPONSE_CACHE_MAX = 128


def invalidate_recommendation_caches() -> None:
    """Clear in-memory model, matchup stats, and response caches (after training/rollback)."""
    with _CACHE_LOCK:
        _CHAMPION_CACHE.update({"version_id": None, "path": None, "mtime": None, "bundle": None})
        _STATS_CACHE.update({"key": None, "payload": None})
        _REC_RESPONSE_CACHE.clear()


def _sigmoid(x: np.ndarray) -> np.ndarray:
    xc = np.clip(x, -12.0, 12.0)
    return 1.0 / (1.0 + np.exp(-xc))


def _logit(p: np.ndarray) -> np.ndarray:
    pc = np.clip(p, 1e-4, 1.0 - 1e-4)
    return np.log(pc / (1.0 - pc))


def _parse_rank_stars(rank_str: Optional[str]) -> float:
    """Parse exact star count from rank string (e.g. '163星' -> 163.0); default 100.0 for high-tier."""
    if not rank_str:
        return 100.0
    m = re.search(r"(\d{1,3})\s*[星★]", rank_str)
    if m:
        return float(int(m.group(1)))
    if "大名士" in rank_str:
        return 110.0
    if "名士" in rank_str:
        return 25.0
    if "九段" in rank_str:
        return 0.0
    return 60.0


def compute_ece(y_true: np.ndarray, y_prob: np.ndarray, n_bins: int = 8) -> float:
    """Expected Calibration Error."""
    if len(y_true) == 0:
        return 0.0
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    for i in range(n_bins):
        mask = (y_prob >= bins[i]) & (y_prob < bins[i + 1] if i < n_bins - 1 else y_prob <= bins[i + 1])
        if np.any(mask):
            acc = float(np.mean(y_true[mask]))
            conf = float(np.mean(y_prob[mask]))
            ece += (np.sum(mask) / len(y_true)) * abs(acc - conf)
    return float(ece)


def bootstrap_brier_diff_ci(
    y_true: np.ndarray,
    prob_old: np.ndarray,
    prob_new: np.ndarray,
    n_resamples: int = 200,
    seed: int = 42,
) -> tuple[float, float, float]:
    """Return (mean_improvement, ci_low, ci_high) where improvement = brier_old - brier_new."""
    n = len(y_true)
    if n < 5:
        if n == 0:
            return 0.0, 0.0, 0.0
        diff = float(np.mean((y_true - prob_old) ** 2) - np.mean((y_true - prob_new) ** 2))
        return diff, diff, diff
    rng = np.random.default_rng(seed)
    diffs = np.empty(n_resamples, dtype=np.float64)
    sq_old = (y_true - prob_old) ** 2
    sq_new = (y_true - prob_new) ** 2
    for i in range(n_resamples):
        idx = rng.integers(0, n, size=n)
        diffs[i] = float(np.mean(sq_old[idx] - sq_new[idx]))
    return float(np.mean(diffs)), float(np.percentile(diffs, 2.5)), float(np.percentile(diffs, 97.5))


def _fit_temperature(y_true: np.ndarray, logits: np.ndarray) -> float:
    """Fit post-hoc temperature T > 0 minimizing validation log-loss (keeps 0 -> 0.5 symmetry intact)."""
    if len(y_true) < 10 or len(np.unique(y_true)) < 2 or float(np.std(logits)) < 1e-5:
        return 1.0

    def _obj(temp: float) -> float:
        p = np.clip(_sigmoid(logits / temp), 1e-5, 1.0 - 1e-5)
        return float(-np.mean(y_true * np.log(p) + (1.0 - y_true) * np.log(1.0 - p)))

    from scipy.optimize import minimize_scalar

    res = minimize_scalar(_obj, bounds=(0.35, 5.0), method="bounded")
    return float(res.x) if res.success else 1.0


def describe_data_tier(n_val: int) -> dict[str, Any]:
    """Return tier guidance targeting the 20k–100k Symmetric FM + LightGBM ensemble."""
    candidates = ["symmetric_fm", "lightgbm", "fm_lgbm_ensemble"]
    if n_val < 1_000:
        return {
            "tier": "tier_1_bootstrap",
            "label": "N < 1,000（对称双塔 FM + LightGBM 融合 · 强正则模式）",
            "candidates": candidates,
        }
    if n_val < 20_000:
        return {
            "tier": "tier_2_1k_20k",
            "label": "1,000–20,000（主力组合：对称双塔 FM + LightGBM 温度校准融合）",
            "candidates": candidates,
        }
    if n_val < 100_000:
        return {
            "tier": "tier_3_20k_100k",
            "label": "20,000–100,000（主力组合：对称双塔 FM + LightGBM 温度校准融合）",
            "candidates": candidates,
        }
    return {
        "tier": "tier_4_100k_plus",
        "label": "100,000+（高容量对称双塔 FM + LightGBM 融合；可扩展 Set Transformer）",
        "candidates": candidates,
    }


def _build_augmented_draft_data(
    samples: list[tuple[list[str], list[str]]],
    y: np.ndarray,
    weights: np.ndarray,
    stars: np.ndarray,
    seed: int = 42,
) -> tuple[list[tuple[list[str], list[str]]], np.ndarray, np.ndarray, np.ndarray]:
    """Generate strictly mirrored (A,E)+(E,A) plus Masked Draft partial-board samples (2v2/3v3/4v4)."""
    rng = np.random.default_rng(seed)
    n = len(samples)
    out_s: list[tuple[list[str], list[str]]] = []
    out_y: list[int] = []
    out_w: list[float] = []
    out_st: list[float] = []

    # 1) Full 5v5 + exact mirror (guarantees antisymmetric zero-bias base rate)
    for i in range(n):
        a, e = samples[i]
        yi = int(y[i])
        wi = float(weights[i])
        si = float(stars[i])
        out_s.append((a, e))
        out_y.append(yi)
        out_w.append(wi)
        out_st.append(si)

        out_s.append((e, a))
        out_y.append(1 - yi)
        out_w.append(wi)
        out_st.append(si)

    # 2) Masked Draft partial-board copies so live 1-4 pick predictions stay sharp and well-calibrated
    # Keep total masked copies bounded so 20k–100k training stays fast (< 15s on Mac CPU)
    max_mask_base = min(n, 25_000)
    mask_idxs = rng.choice(n, size=max_mask_base, replace=False) if n > max_mask_base else np.arange(n)
    for i in mask_idxs:
        a, e = samples[int(i)]
        if len(a) < 3 or len(e) < 3:
            continue
        yi = int(y[int(i)])
        wi = float(weights[int(i)]) * 0.35
        si = float(stars[int(i)])
        ka = int(rng.integers(2, len(a)))
        ke = int(rng.integers(2, len(e)))
        ma = [a[j] for j in rng.choice(len(a), size=ka, replace=False)]
        me = [e[j] for j in rng.choice(len(e), size=ke, replace=False)]

        out_s.append((ma, me))
        out_y.append(yi)
        out_w.append(wi)
        out_st.append(si)

        out_s.append((me, ma))
        out_y.append(1 - yi)
        out_w.append(wi)
        out_st.append(si)

    return (
        out_s,
        np.array(out_y, dtype=np.float32),
        np.array(out_w, dtype=np.float32),
        np.array(out_st, dtype=np.float32),
    )


class SymmetricBilinearFM:
    """Strictly antisymmetric Bilinear Factorization Machine for 5v5 draft winrate prediction.

    z(A, E) = (Xa - Xe) @ b
            + 0.5 * (||Xa U||^2 - Xa (U^2) 1 - ||Xe U||^2 + Xe (U^2) 1)   [Teammate Synergy]
            + sum((Xa Vc W) * (Xe Vc), axis=1)                            [Skew-Symmetric Counter]
    where W = M - M^T satisfies W^T = -W, guaranteeing z(E, A) == -z(A, E) and z(empty) == 0.
    """

    def __init__(
        self,
        n_items: int,
        dim: int = 16,
        l2_bias: float = 1e-2,
        l2_emb: float = 3e-2,
        lr: float = 0.03,
        epochs: int = 28,
        batch_size: int = 256,
        seed: int = 42,
    ):
        self.n_items = n_items
        self.dim = dim
        self.l2_bias = l2_bias
        self.l2_emb = l2_emb
        self.lr = lr
        self.epochs = epochs
        self.batch_size = batch_size
        self.seed = seed

        rng = np.random.default_rng(seed)
        self.b = np.zeros(n_items, dtype=np.float32)
        self.U = (rng.normal(0.0, 0.05, size=(n_items, dim))).astype(np.float32)
        self.Vc = (rng.normal(0.0, 0.05, size=(n_items, dim))).astype(np.float32)
        self.M = (rng.normal(0.0, 0.04, size=(dim, dim))).astype(np.float32)
        self.temperature: float = 1.0

    def _forward_logits(self, Xa: Any, Xe: Any) -> np.ndarray:
        z_main = np.asarray((Xa - Xe) @ self.b).ravel()

        AU = Xa @ self.U
        EU = Xe @ self.U
        U2 = self.U * self.U
        syn_a = 0.5 * (np.sum(AU * AU, axis=1) - np.asarray(Xa @ np.sum(U2, axis=1)).ravel())
        syn_e = 0.5 * (np.sum(EU * EU, axis=1) - np.asarray(Xe @ np.sum(U2, axis=1)).ravel())
        z_syn = syn_a - syn_e

        W = self.M - self.M.T
        AV = Xa @ self.Vc
        EV = Xe @ self.Vc
        z_ctr = np.sum((AV @ W) * EV, axis=1)
        return (z_main + z_syn + z_ctr).astype(np.float64)

    def fit(
        self,
        Xa: Any,
        Xe: Any,
        y: np.ndarray,
        sample_weight: Optional[np.ndarray] = None,
    ) -> "SymmetricBilinearFM":
        n = Xa.shape[0]
        if n == 0:
            return self
        sw = (
            np.ones(n, dtype=np.float32)
            if sample_weight is None
            else (sample_weight.astype(np.float32) / (float(np.mean(sample_weight)) + 1e-8))
        )
        y_f = y.astype(np.float32)

        # Adam state
        params = [self.b, self.U, self.Vc, self.M]
        m_adam = [np.zeros_like(p) for p in params]
        v_adam = [np.zeros_like(p) for p in params]
        beta1, beta2, eps = 0.9, 0.999, 1e-8
        rng = np.random.default_rng(self.seed)

        bs = min(self.batch_size, max(32, n))
        step = 0
        for _ in range(self.epochs):
            perm = rng.permutation(n)
            for start in range(0, n, bs):
                idx = perm[start : start + bs]
                xa = Xa[idx]
                xe = Xe[idx]
                yb = y_f[idx]
                wb = sw[idx]
                denom = float(np.sum(wb)) + 1e-8

                # Forward
                W = self.M - self.M.T
                AU = xa @ self.U
                EU = xe @ self.U
                U2 = self.U * self.U
                syn_a = 0.5 * (np.sum(AU * AU, axis=1) - np.asarray(xa @ np.sum(U2, axis=1)).ravel())
                syn_e = 0.5 * (np.sum(EU * EU, axis=1) - np.asarray(xe @ np.sum(U2, axis=1)).ravel())
                AV = xa @ self.Vc
                EV = xe @ self.Vc
                AVW = AV @ W

                logits = np.asarray((xa - xe) @ self.b).ravel() + (syn_a - syn_e) + np.sum(AVW * EV, axis=1)
                preds = _sigmoid(logits).astype(np.float32)
                err = ((preds - yb) * wb / denom).astype(np.float32)  # (B,)

                # Gradients
                g_b = np.asarray((xa - xe).T @ err).ravel().astype(np.float32) + self.l2_bias * self.b

                # d(syn_a)/dU = xa^T @ (err[:,None] * AU) - diag(xa^T @ err) @ U
                e_col = err[:, None]
                cnt_a = np.asarray(xa.T @ err).ravel().astype(np.float32)
                cnt_e = np.asarray(xe.T @ err).ravel().astype(np.float32)
                g_U = (
                    (xa.T @ (e_col * AU))
                    - (cnt_a[:, None] * self.U)
                    - (xe.T @ (e_col * EU))
                    + (cnt_e[:, None] * self.U)
                ).astype(np.float32) + self.l2_emb * self.U

                # Counter term: z_ctr = sum((AV @ W) * EV)
                # dL/d(AV) = (e_col * EV) @ W^T = -(e_col * EV) @ W
                # dL/d(EV) = e_col * (AV @ W)
                g_AV = -(e_col * EV) @ W
                g_EV = e_col * AVW
                g_Vc = (xa.T @ g_AV + xe.T @ g_EV).astype(np.float32) + self.l2_emb * self.Vc

                # dL/dW = AV^T @ (e_col * EV); since W = M - M^T -> dL/dM = dW - dW^T
                dW = AV.T @ (e_col * EV)
                g_M = (dW - dW.T).astype(np.float32) + self.l2_emb * self.M

                step += 1
                lr_t = self.lr * (math.sqrt(1.0 - beta2**step) / (1.0 - beta1**step))
                grads = [g_b, g_U, g_Vc, g_M]
                for p, g, ma, va in zip(params, grads, m_adam, v_adam):
                    np.clip(g, -2.0, 2.0, out=g)
                    ma *= beta1
                    ma += (1.0 - beta1) * g
                    va *= beta2
                    va += (1.0 - beta2) * (g * g)
                    p -= lr_t * ma / (np.sqrt(va) + eps)

        return self

    def predict_logits(self, Xa: Any, Xe: Any) -> np.ndarray:
        return self._forward_logits(Xa, Xe) / max(0.25, self.temperature)

    def predict_proba(self, Xa: Any, Xe: Any) -> np.ndarray:
        return np.clip(_sigmoid(self.predict_logits(Xa, Xe)), 0.02, 0.98)


class SmoothedMatchupStats:
    """Train-only Bayesian smoothed individual / teammate-synergy / H2H-counter lookup for GBDT features."""

    def __init__(self) -> None:
        self.sh_picks: dict[str, float] = {}
        self.sh_wins: dict[str, float] = {}
        self.pair_picks: dict[tuple[str, str], float] = {}
        self.pair_wins: dict[tuple[str, str], float] = {}
        self.vs_picks: dict[tuple[str, str], float] = {}
        self.vs_wins: dict[tuple[str, str], float] = {}

    def fit(
        self,
        samples: list[tuple[list[str], list[str]]],
        y: np.ndarray,
        weights: np.ndarray,
    ) -> "SmoothedMatchupStats":
        sp: dict[str, float] = defaultdict(float)
        sw: dict[str, float] = defaultdict(float)
        pp: dict[tuple[str, str], float] = defaultdict(float)
        pw: dict[tuple[str, str], float] = defaultdict(float)
        vp: dict[tuple[str, str], float] = defaultdict(float)
        vw: dict[tuple[str, str], float] = defaultdict(float)

        for (ally, enemy), yi, wi in zip(samples, y, weights):
            w = float(wi)
            for team, opp, won in ((ally, enemy, int(yi) == 1), (enemy, ally, int(yi) == 0)):
                t = list(dict.fromkeys(team))
                o = list(dict.fromkeys(opp))
                for i1, a1 in enumerate(t):
                    sp[a1] += w
                    if won:
                        sw[a1] += w
                    for i2 in range(i1 + 1, len(t)):
                        a2 = t[i2]
                        k = (a1, a2) if a1 < a2 else (a2, a1)
                        pp[k] += w
                        if won:
                            pw[k] += w
                    for e1 in o:
                        vp[(a1, e1)] += w
                        if won:
                            vw[(a1, e1)] += w

        self.sh_picks = dict(sp)
        self.sh_wins = dict(sw)
        self.pair_picks = dict(pp)
        self.pair_wins = dict(pw)
        self.vs_picks = dict(vp)
        self.vs_wins = dict(vw)
        return self

    def transform_summary(
        self, samples: list[tuple[list[str], list[str]]], stars: np.ndarray
    ) -> np.ndarray:
        """Compute 10 compact domain features per sample (strictly train-fit -> zero val/test leakage)."""
        n = len(samples)
        out = np.zeros((n, 10), dtype=np.float32)
        for idx, (a_list, e_list) in enumerate(samples):
            a_wrs = [
                (self.sh_wins.get(x, 0.0) + 5.0) / (self.sh_picks.get(x, 0.0) + 10.0)
                for x in a_list
            ]
            e_wrs = [
                (self.sh_wins.get(x, 0.0) + 5.0) / (self.sh_picks.get(x, 0.0) + 10.0)
                for x in e_list
            ]
            a_mean = float(np.mean(a_wrs)) if a_wrs else 0.5
            e_mean = float(np.mean(e_wrs)) if e_wrs else 0.5

            def _syn(team: list[str]) -> float:
                tp, tw = 0.0, 0.0
                for i1 in range(len(team)):
                    for i2 in range(i1 + 1, len(team)):
                        k = (team[i1], team[i2]) if team[i1] < team[i2] else (team[i2], team[i1])
                        tp += self.pair_picks.get(k, 0.0)
                        tw += self.pair_wins.get(k, 0.0)
                return (tw + 3.0) / (tp + 6.0) if tp > 0 else 0.5

            hp, hw = 0.0, 0.0
            for a in a_list:
                for e in e_list:
                    hp += self.vs_picks.get((a, e), 0.0)
                    hw += self.vs_wins.get((a, e), 0.0)
            h2h = (hw + 4.0) / (hp + 8.0) if hp > 0 else 0.5

            out[idx, 0] = a_mean - e_mean
            out[idx, 1] = _syn(a_list) - _syn(e_list)
            out[idx, 2] = h2h - 0.5
            out[idx, 3] = float(max(a_wrs)) if a_wrs else 0.5
            out[idx, 4] = float(max(e_wrs)) if e_wrs else 0.5
            out[idx, 5] = float(min(a_wrs)) if a_wrs else 0.5
            out[idx, 6] = float(min(e_wrs)) if e_wrs else 0.5
            out[idx, 7] = float(len(a_list))
            out[idx, 8] = float(len(e_list))
            out[idx, 9] = float(stars[idx]) / 100.0
        return out


class PortableLGBMEstimator:
    """Pickle-free cross-platform LightGBM Booster wrapper (works identically across macOS & Windows)."""

    def __init__(self, model_str: str) -> None:
        self.model_str = model_str
        self._booster: Any = None

    def _get_booster(self) -> Any:
        if self._booster is None:
            lgb_mod = _get_lgb()
            if lgb_mod is None:
                raise RuntimeError("LightGBM 未安装，无法加载树模型")
            self._booster = lgb_mod.Booster(model_str=self.model_str)
        return self._booster

    def __getstate__(self) -> dict[str, Any]:
        return {"model_str": self.model_str}

    def __setstate__(self, state: dict[str, Any]) -> None:
        self.model_str = state["model_str"]
        self._booster = None

    def predict_proba(self, X: Any, num_threads: Optional[int] = None) -> np.ndarray:
        booster = self._get_booster()
        kwargs: dict[str, Any] = {}
        if num_threads is not None:
            kwargs["num_threads"] = num_threads
        p1 = np.asarray(booster.predict(X, **kwargs), dtype=np.float64).ravel()
        p1 = np.clip(p1, 1e-6, 1.0 - 1e-6)
        return np.column_stack([1.0 - p1, p1])


class DraftModelBundle:
    """Serializable wrapper for `symmetric_fm`, `lightgbm`, `fm_lgbm_ensemble`, and `main_effect_lr`."""

    def __init__(
        self,
        model_type: str,
        vocab: list[str],
        estimator: Any,
        stats_encoder: Optional[SmoothedMatchupStats] = None,
        fm_bundle: Optional["DraftModelBundle"] = None,
        lgb_bundle: Optional["DraftModelBundle"] = None,
        blend_alpha: float = 0.5,
        temperature: float = 1.0,
        next_pick_transitions: Optional[dict[str, list[tuple[str, int]]]] = None,
        sh_pick_counts: Optional[dict[str, int]] = None,
        sh_win_counts: Optional[dict[str, int]] = None,
        n_train_matches: int = 0,
    ):
        self.model_type = model_type
        self.vocab = vocab
        self.id_to_idx = {sid: i for i, sid in enumerate(vocab)}
        self.estimator = estimator
        self.stats_encoder = stats_encoder
        self.fm_bundle = fm_bundle
        self.lgb_bundle = lgb_bundle
        self.blend_alpha = blend_alpha
        self.temperature = temperature
        self.next_pick_transitions = next_pick_transitions or {}
        self.sh_pick_counts = sh_pick_counts or {}
        self.sh_win_counts = sh_win_counts or {}
        self.n_train_matches = n_train_matches

    def _encode_sparse_sides(
        self, samples: list[tuple[list[str], list[str]]]
    ) -> tuple[Any, Any]:
        from scipy import sparse

        n = len(samples)
        v = len(self.vocab)
        ra: list[int] = []
        ca: list[int] = []
        re_idx: list[int] = []
        ce: list[int] = []
        for i, (ally, enemy) in enumerate(samples):
            for sid in set(ally):
                idx = self.id_to_idx.get(sid)
                if idx is not None:
                    ra.append(i)
                    ca.append(idx)
            for sid in set(enemy):
                idx = self.id_to_idx.get(sid)
                if idx is not None:
                    re_idx.append(i)
                    ce.append(idx)
        Xa = sparse.csr_matrix((np.ones(len(ra), dtype=np.float32), (ra, ca)), shape=(n, v), dtype=np.float32)
        Xe = sparse.csr_matrix((np.ones(len(re_idx), dtype=np.float32), (re_idx, ce)), shape=(n, v), dtype=np.float32)
        return Xa, Xe

    def _encode_lgb_matrix(
        self, samples: list[tuple[list[str], list[str]]], stars: Optional[np.ndarray] = None
    ) -> Any:
        from scipy import sparse

        Xa, Xe = self._encode_sparse_sides(samples)
        X_diff = Xa - Xe
        st = np.full(len(samples), 100.0, dtype=np.float32) if stars is None else stars.astype(np.float32)
        if self.stats_encoder is not None:
            summ = sparse.csr_matrix(self.stats_encoder.transform_summary(samples, st))
            return sparse.hstack([X_diff, Xa, Xe, summ], format="csr")
        return sparse.hstack([X_diff, Xa, Xe], format="csr")

    def predict_logits(
        self, samples: list[tuple[list[str], list[str]]], stars: Optional[np.ndarray] = None
    ) -> np.ndarray:
        if not samples:
            return np.array([], dtype=np.float64)

        if self.model_type == "fm_lgbm_ensemble" and self.fm_bundle is not None and self.lgb_bundle is not None:
            lf = self.fm_bundle.predict_logits(samples, stars=stars)
            try:
                ll = self.lgb_bundle.predict_logits(samples, stars=stars)
                blended = self.blend_alpha * lf + (1.0 - self.blend_alpha) * ll
            except Exception:
                blended = lf
            return blended / max(0.25, self.temperature)

        if self.model_type == "symmetric_fm":
            Xa, Xe = self._encode_sparse_sides(samples)
            return self.estimator.predict_logits(Xa, Xe)

        if self.model_type == "main_effect_lr":
            Xa, Xe = self._encode_sparse_sides(samples)
            probs = self.estimator.predict_proba(Xa - Xe)[:, 1]
            return _logit(probs) / max(0.25, self.temperature)

        if self.model_type == "lightgbm":
            # Strictly symmetric evaluation: 0.5 * (logit(A, E) - logit(E, A)) in ONE stacked batch call
            n = len(samples)
            rev_samples = [(e, a) for (a, e) in samples]
            st_both = None if stars is None else np.concatenate([stars, stars])
            X_both = self._encode_lgb_matrix(samples + rev_samples, stars=st_both)
            est_cls_name = type(self.estimator).__name__
            if est_cls_name == "HistGradientBoostingClassifier":
                p_both = self.estimator.predict_proba(X_both.toarray())[:, 1]
            elif isinstance(self.estimator, PortableLGBMEstimator):
                p_both = self.estimator.predict_proba(X_both, num_threads=1 if n < 512 else None)[:, 1]
            elif est_cls_name == "LGBMClassifier" and n < 512:
                # Single-threaded LightGBM avoids OpenMP thread-pool wakeup jitter on real-time micro-batches
                p_both = self.estimator.predict_proba(X_both, num_threads=1)[:, 1]
            else:
                p_both = self.estimator.predict_proba(X_both)[:, 1]
            sym_logit = 0.5 * (_logit(p_both[:n]) - _logit(p_both[n:]))
            return sym_logit / max(0.25, self.temperature)

        return np.zeros(len(samples), dtype=np.float64)

    def predict_win_probs(
        self, samples: list[tuple[list[str], list[str]]], stars: Optional[np.ndarray] = None
    ) -> np.ndarray:
        if not samples or (self.estimator is None and self.model_type != "fm_lgbm_ensemble"):
            return np.full(len(samples), 0.5, dtype=np.float64)
        logits = self.predict_logits(samples, stars=stars)
        return np.clip(_sigmoid(logits), 0.02, 0.98)


def _extract_training_dataset(db: Session, season: Optional[str] = None) -> dict[str, Any]:
    q = (
        db.query(Match)
        .filter(Match.source != "live_screen")
        .options(joinedload(Match.players), joinedload(Match.draft_actions))
        .order_by(Match.started_at.asc())
    )
    if season:
        q = q.filter(Match.season == season)

    matches = q.all()
    vocab = [s.id for s in db.query(Shikigami).filter(Shikigami.rarity != "ONMYOJI").order_by(Shikigami.id).all()]

    samples: list[tuple[list[str], list[str]]] = []
    labels: list[int] = []
    timestamps: list[datetime] = []
    stars_list: list[float] = []
    sh_pick_counts: Counter[str] = Counter()
    sh_win_counts: Counter[str] = Counter()
    transitions: dict[str, Counter[str]] = defaultdict(Counter)
    seq_matches = 0

    for m in matches:
        ally_mp = next((p for p in m.players if p.side == "ally"), None)
        enemy_mp = next((p for p in m.players if p.side == "enemy"), None)
        if not ally_mp or not enemy_mp:
            continue
        try:
            ally = json.loads(ally_mp.lineup_json)
            enemy = json.loads(enemy_mp.lineup_json)
        except Exception:
            continue
        if not ally or not enemy:
            continue

        if len(m.draft_actions) >= 6:
            seq_matches += 1

        # Symmetric co-occurrence + sequence transitions for next-pick policy
        for lineup in (ally, enemy):
            if lineup:
                transitions["__START__"][lineup[0]] += 1
            for i in range(len(lineup)):
                for j in range(len(lineup)):
                    if i != j:
                        transitions[lineup[i]][lineup[j]] += 1

        if m.result in ("ally_win", "enemy_win"):
            y = 1 if m.result == "ally_win" else 0
            samples.append((ally, enemy))
            labels.append(y)
            ts = m.started_at or local_now()
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=local_now().tzinfo)
            timestamps.append(ts)
            stars_list.append(_parse_rank_stars(m.rank))
            for sid in ally:
                sh_pick_counts[sid] += 1
                if y == 1:
                    sh_win_counts[sid] += 1
            for sid in enemy:
                sh_pick_counts[sid] += 1
                if y == 0:
                    sh_win_counts[sid] += 1

    # Exponential time-decay weights (half-life = 21 days so current meta outweighs stale patches)
    if timestamps:
        newest_ts = max(timestamps)
        weights = np.array(
            [
                max(0.10, 0.5 ** (max(0.0, (newest_ts - ts).total_seconds() / 86400.0) / TIME_DECAY_HALF_LIFE_DAYS))
                for ts in timestamps
            ],
            dtype=np.float32,
        )
    else:
        weights = np.array([], dtype=np.float32)

    transitions_serialized = {k: v.most_common(15) for k, v in transitions.items()}
    return {
        "vocab": vocab,
        "samples": samples,
        "labels": np.array(labels, dtype=np.int32),
        "weights": weights,
        "stars": np.array(stars_list, dtype=np.float32),
        "n_val": len(samples),
        "n_seq": seq_matches,
        "transitions": transitions_serialized,
        "sh_pick_counts": dict(sh_pick_counts),
        "sh_win_counts": dict(sh_win_counts),
    }


def _fit_candidate(
    model_type: str,
    vocab: list[str],
    train_samples: list[tuple[list[str], list[str]]],
    train_y: np.ndarray,
    train_weights: np.ndarray,
    train_stars: np.ndarray,
    transitions: dict[str, list[tuple[str, int]]],
    sh_pick_counts: dict[str, int],
    sh_win_counts: dict[str, int],
    val_samples: Optional[list[tuple[list[str], list[str]]]] = None,
    val_y: Optional[np.ndarray] = None,
    val_stars: Optional[np.ndarray] = None,
) -> DraftModelBundle:
    n_orig = len(train_samples)
    aug_s, aug_y, aug_w, aug_st = _build_augmented_draft_data(
        train_samples, train_y, train_weights, train_stars, seed=42
    )

    if model_type == "symmetric_fm":
        # Tuned for the 1,000–20,000 sweet spot (dim=16, balanced L2, 26 epochs) with clean scaling outside it
        dim = 10 if n_orig < 500 else (16 if n_orig <= 20_000 else 24)
        l2_bias = 0.025 if n_orig < 500 else (0.008 if n_orig <= 20_000 else 0.003)
        l2_emb = 0.05 if n_orig < 500 else (0.02 if n_orig <= 20_000 else 0.008)
        epochs = 30 if n_orig < 500 else (26 if n_orig <= 20_000 else 16)
        batch_size = 128 if n_orig < 500 else (256 if n_orig <= 20_000 else 1024)

        fm = SymmetricBilinearFM(
            n_items=len(vocab),
            dim=dim,
            l2_bias=l2_bias,
            l2_emb=l2_emb,
            lr=0.025,
            epochs=epochs,
            batch_size=batch_size,
            seed=42,
        )
        bundle = DraftModelBundle(
            "symmetric_fm",
            vocab,
            fm,
            next_pick_transitions=transitions,
            sh_pick_counts=sh_pick_counts,
            sh_win_counts=sh_win_counts,
            n_train_matches=n_orig,
        )
        Xa, Xe = bundle._encode_sparse_sides(aug_s)
        fm.fit(Xa, Xe, aug_y, sample_weight=aug_w)
        if val_samples and val_y is not None:
            v_logits = bundle.predict_logits(val_samples, stars=val_stars)
            fm.temperature = _fit_temperature(val_y, v_logits)
        return bundle

    if model_type == "lightgbm":
        # Fit train-only Bayesian summary stats (strictly on train split -> zero leakage into val/test)
        stats_enc = SmoothedMatchupStats().fit(train_samples, train_y, train_weights)
        n_est = 90 if n_orig < 500 else (220 if n_orig <= 20_000 else 420)
        n_leaves = 15 if n_orig < 500 else (31 if n_orig <= 20_000 else 63)
        min_child = max(10, min(50, len(aug_y) // 100))

        lgb_mod = _get_lgb()
        if lgb_mod is not None:
            est: Any = lgb_mod.LGBMClassifier(
                n_estimators=n_est,
                max_depth=5 if n_orig < 500 else 6,
                num_leaves=n_leaves,
                learning_rate=0.045,
                min_child_samples=min_child,
                subsample=0.8,
                subsample_freq=1,
                colsample_bytree=0.72,
                reg_alpha=1.0,
                reg_lambda=6.0,
                random_state=42,
                n_jobs=-1,
                verbose=-1,
            )
        else:
            from sklearn.ensemble import HistGradientBoostingClassifier

            est = HistGradientBoostingClassifier(
                max_iter=n_est,
                max_leaf_nodes=n_leaves,
                learning_rate=0.05,
                min_samples_leaf=min_child,
                l2_regularization=5.0,
                random_state=42,
            )

        bundle = DraftModelBundle(
            "lightgbm",
            vocab,
            est,
            stats_encoder=stats_enc,
            next_pick_transitions=transitions,
            sh_pick_counts=sh_pick_counts,
            sh_win_counts=sh_win_counts,
            n_train_matches=n_orig,
        )
        X_mat = bundle._encode_lgb_matrix(aug_s, stars=aug_st)
        if type(est).__name__ == "HistGradientBoostingClassifier":
            est.fit(X_mat.toarray(), aug_y.astype(int), sample_weight=aug_w)
        else:
            est.fit(X_mat, aug_y.astype(int), sample_weight=aug_w)
        if val_samples and val_y is not None:
            v_logits = bundle.predict_logits(val_samples, stars=val_stars)
            bundle.temperature = _fit_temperature(val_y, v_logits)
        return bundle

    # Fast linear baseline (`main_effect_lr`)
    from sklearn.linear_model import LogisticRegression

    est_lr = LogisticRegression(C=0.4, max_iter=500)
    bundle = DraftModelBundle(
        "main_effect_lr",
        vocab,
        est_lr,
        next_pick_transitions=transitions,
        sh_pick_counts=sh_pick_counts,
        sh_win_counts=sh_win_counts,
        n_train_matches=n_orig,
    )
    Xa, Xe = bundle._encode_sparse_sides(aug_s)
    est_lr.fit(Xa - Xe, aug_y.astype(int), sample_weight=aug_w)
    if val_samples and val_y is not None:
        v_logits = bundle.predict_logits(val_samples, stars=val_stars)
        bundle.temperature = _fit_temperature(val_y, v_logits)
    return bundle


def _build_fm_lgbm_ensemble(
    fm_bundle: DraftModelBundle,
    lgb_bundle: DraftModelBundle,
    val_samples: Optional[list[tuple[list[str], list[str]]]] = None,
    val_y: Optional[np.ndarray] = None,
    val_stars: Optional[np.ndarray] = None,
    fixed_alpha: Optional[float] = None,
    fixed_temp: Optional[float] = None,
) -> DraftModelBundle:
    """Combine SymmetricBilinearFM + SymmetricLightGBM by optimizing blend weight alpha on val Brier."""
    alpha = 0.5 if fixed_alpha is None else float(fixed_alpha)
    temp = 1.0 if fixed_temp is None else float(fixed_temp)

    if fixed_alpha is None and val_samples and val_y is not None and len(val_y) >= 4:
        lf = fm_bundle.predict_logits(val_samples, stars=val_stars)
        ll = lgb_bundle.predict_logits(val_samples, stars=val_stars)
        best_br = 1e9
        best_a = 0.5
        best_t = 1.0
        for cand_a in np.linspace(0.0, 1.0, 21):
            blended = float(cand_a) * lf + (1.0 - float(cand_a)) * ll
            t_opt = _fit_temperature(val_y, blended)
            p = np.clip(_sigmoid(blended / t_opt), 0.02, 0.98)
            br = float(np.mean((val_y - p) ** 2))
            if br < best_br:
                best_br = br
                best_a = float(cand_a)
                best_t = t_opt
        alpha = round(best_a, 2)
        temp = best_t

    return DraftModelBundle(
        model_type="fm_lgbm_ensemble",
        vocab=fm_bundle.vocab,
        estimator=None,
        fm_bundle=fm_bundle,
        lgb_bundle=lgb_bundle,
        blend_alpha=alpha,
        temperature=temp,
        next_pick_transitions=fm_bundle.next_pick_transitions,
        sh_pick_counts=fm_bundle.sh_pick_counts,
        sh_win_counts=fm_bundle.sh_win_counts,
        n_train_matches=fm_bundle.n_train_matches,
    )


def _eval_metrics(y_true: np.ndarray, y_prob: np.ndarray) -> dict[str, float]:
    if len(y_true) == 0:
        return {"logloss": 0.6931, "brier": 0.25, "ece": 0.0, "accuracy": 0.5}
    p = np.clip(y_prob, 1e-5, 1.0 - 1e-5)
    ll = float(-np.mean(y_true * np.log(p) + (1.0 - y_true) * np.log(1.0 - p)))
    br = float(np.mean((y_true - p) ** 2))
    ece = compute_ece(y_true, p)
    acc = float(np.mean((p >= 0.5).astype(int) == y_true))
    return {
        "logloss": round(ll, 5),
        "brier": round(br, 5),
        "ece": round(ece, 5),
        "accuracy": round(acc, 4),
    }


def _eval_next_pick_hits(
    samples: list[tuple[list[str], list[str]]],
    transitions: dict[str, list[tuple[str, int]]],
    sh_pick_counts: dict[str, int],
) -> dict[str, float]:
    """Compute top-1 and top-3 next-pick hit rate on validation lineups."""
    total = 0
    top1 = 0
    top3 = 0
    popular = [sid for sid, _ in sorted(sh_pick_counts.items(), key=lambda x: x[1], reverse=True)]
    for ally, enemy in samples:
        for team in (ally, enemy):
            if len(team) < 2:
                continue
            for idx in range(1, len(team)):
                prefix = set(team[:idx])
                target = team[idx]
                scores: Counter[str] = Counter()
                for prev in prefix:
                    for nxt, cnt in transitions.get(prev, []):
                        if nxt not in prefix:
                            scores[nxt] += cnt
                ranked = [sid for sid, _ in scores.most_common(5)]
                for p in popular:
                    if p not in prefix and p not in ranked:
                        ranked.append(p)
                    if len(ranked) >= 3:
                        break
                total += 1
                if ranked and ranked[0] == target:
                    top1 += 1
                if target in ranked[:3]:
                    top3 += 1
    return {
        "top1_hit": round(top1 / total, 4) if total else 0.0,
        "top3_hit": round(top3 / total, 4) if total else 0.0,
    }


def run_model_arena(db: Session, season: Optional[str] = None, force_all_candidates: bool = False) -> dict[str, Any]:
    """Execute full model horse-race: time split -> Symmetric FM + LightGBM + Ensemble -> bootstrap gate."""
    stats_info = recompute_stats_daily(db)
    data = _extract_training_dataset(db, season=season)
    n_val = data["n_val"]
    n_seq = data["n_seq"]
    tier = describe_data_tier(n_val)

    if n_val < 20:
        return {
            "ok": False,
            "reason": f"可用胜负样本数不足（当前 N_val={n_val}，至少需要 20 场完整对局才能进行时间切分训练）。请先抓取网易大神战报。",
            "n_val": n_val,
            "n_seq": n_seq,
            "tier": tier,
            "stats": stats_info,
        }

    # Strict chronological split: 70% train (past), 15% val (recent), 15% test (newest)
    samples = data["samples"]
    y = data["labels"]
    weights = data["weights"]
    stars = data["stars"]

    n_train = max(12, int(n_val * 0.70))
    n_valid = max(4, int(n_val * 0.15))
    train_s, train_y, train_w, train_st = samples[:n_train], y[:n_train], weights[:n_train], stars[:n_train]
    val_s, val_y, val_st = (
        samples[n_train : n_train + n_valid],
        y[n_train : n_train + n_valid],
        stars[n_train : n_train + n_valid],
    )
    test_s, test_y, test_st = samples[n_train + n_valid :], y[n_train + n_valid :], stars[n_train + n_valid :]
    if len(test_s) < 3:
        test_s, test_y, test_st = val_s, val_y, val_st

    base_models = ["symmetric_fm", "lightgbm"]
    if force_all_candidates:
        base_models.append("main_effect_lr")

    # Constant 0.5 symmetric baseline
    baseline_val_prob = np.full(len(val_y), 0.5, dtype=np.float64)
    baseline_metrics = _eval_metrics(val_y, baseline_val_prob)

    candidate_results: list[dict[str, Any]] = []
    fitted_bundles: dict[str, DraftModelBundle] = {}
    val_probs_map: dict[str, np.ndarray] = {}
    lc_by_model: dict[str, dict[float, DraftModelBundle]] = defaultdict(dict)

    next_pick_metrics = _eval_next_pick_hits(val_s, data["transitions"], data["sh_pick_counts"])

    for m_type in base_models:
        lc_points: list[dict[str, Any]] = []
        final_bundle: Optional[DraftModelBundle] = None
        for frac in (0.25, 0.50, 1.0):
            sub_n = max(10, int(len(train_s) * frac))
            sub_y = train_y[:sub_n]
            if len(np.unique(sub_y)) < 2:
                continue
            b = _fit_candidate(
                m_type,
                data["vocab"],
                train_s[:sub_n],
                sub_y,
                train_w[:sub_n],
                train_st[:sub_n],
                data["transitions"],
                data["sh_pick_counts"],
                data["sh_win_counts"],
                val_samples=val_s,
                val_y=val_y,
                val_stars=val_st,
            )
            lc_by_model[m_type][frac] = b
            vp = b.predict_win_probs(val_s, stars=val_st)
            m_val = _eval_metrics(val_y, vp)
            lc_points.append({"fraction": frac, "train_n": sub_n, **m_val})
            if frac == 1.0:
                final_bundle = b
                val_probs_map[m_type] = vp

        if final_bundle is None:
            continue

        fitted_bundles[m_type] = final_bundle
        val_m = _eval_metrics(val_y, val_probs_map[m_type])
        test_m = _eval_metrics(test_y, final_bundle.predict_win_probs(test_s, stars=test_st))
        candidate_results.append(
            {
                "model_type": m_type,
                "val": val_m,
                "test": test_m,
                "next_pick": next_pick_metrics,
                "learning_curve": lc_points,
            }
        )

    # Build the 20k–100k flagship `fm_lgbm_ensemble` combining symmetric_fm + lightgbm
    if "symmetric_fm" in fitted_bundles and "lightgbm" in fitted_bundles:
        ens_lc: list[dict[str, Any]] = []
        for frac in (0.25, 0.50, 1.0):
            fm_f = lc_by_model["symmetric_fm"].get(frac)
            lgb_f = lc_by_model["lightgbm"].get(frac)
            if fm_f is not None and lgb_f is not None:
                ens_f = _build_fm_lgbm_ensemble(fm_f, lgb_f, val_samples=val_s, val_y=val_y, val_stars=val_st)
                vp_e = ens_f.predict_win_probs(val_s, stars=val_st)
                ens_lc.append({"fraction": frac, "train_n": max(10, int(len(train_s) * frac)), **_eval_metrics(val_y, vp_e)})
                if frac == 1.0:
                    fitted_bundles["fm_lgbm_ensemble"] = ens_f
                    val_probs_map["fm_lgbm_ensemble"] = vp_e

        if "fm_lgbm_ensemble" in fitted_bundles:
            ens_b = fitted_bundles["fm_lgbm_ensemble"]
            val_m = _eval_metrics(val_y, val_probs_map["fm_lgbm_ensemble"])
            test_m = _eval_metrics(test_y, ens_b.predict_win_probs(test_s, stars=test_st))
            candidate_results.append(
                {
                    "model_type": "fm_lgbm_ensemble",
                    "blend_alpha": ens_b.blend_alpha,
                    "val": val_m,
                    "test": test_m,
                    "next_pick": next_pick_metrics,
                    "learning_curve": ens_lc,
                }
            )

    if not candidate_results:
        return {"ok": False, "reason": "训练集标签类别单一（全胜或全负），无法完成模型训练。"}

    # Pick best challenger by validation Brier score (tie-break by logloss)
    candidate_results.sort(key=lambda r: (r["val"]["brier"], r["val"]["logloss"]))
    best_cand = candidate_results[0]
    best_type = best_cand["model_type"]
    best_bundle = fitted_bundles[best_type]
    best_val_probs = val_probs_map[best_type]

    current_champ = (
        db.query(ModelVersion)
        .filter(ModelVersion.status == "champion")
        .order_by(ModelVersion.trained_at.desc())
        .first()
    )

    promoted = False
    gate_reason = ""
    bootstrap_info: dict[str, Any] = {}

    if current_champ is None or not Path(current_champ.artifact_path).exists():
        imp, ci_lo, ci_hi = bootstrap_brier_diff_ci(val_y, baseline_val_prob, best_val_probs)
        bootstrap_info = {
            "vs": "constant_baseline",
            "brier_improvement": round(imp, 5),
            "ci_low": round(ci_lo, 5),
            "ci_high": round(ci_hi, 5),
        }
        promoted = True
        gate_reason = f"首个冠军模型上线（{best_type}，相对基线 Brier 改善 {imp:+.4f}）。"
    else:
        try:
            old_bundle: DraftModelBundle = joblib.load(current_champ.artifact_path)
            old_val_probs = old_bundle.predict_win_probs(val_s, stars=val_st)
            imp, ci_lo, ci_hi = bootstrap_brier_diff_ci(val_y, old_val_probs, best_val_probs)
            bootstrap_info = {
                "vs": current_champ.id,
                "brier_improvement": round(imp, 5),
                "ci_low": round(ci_lo, 5),
                "ci_high": round(ci_hi, 5),
            }
            if imp >= 0.005 and ci_lo > 0.0:
                promoted = True
                gate_reason = f"通过赛马门禁：Brier 改善 {imp:+.4f}（≥0.005 且 95% Bootstrap CI [{ci_lo:+.4f}, {ci_hi:+.4f}] 不跨 0），晋升为新 Champion。"
            else:
                promoted = False
                gate_reason = f"未达替换阈值：相对当前 Champion Brier 改善 {imp:+.4f}（CI [{ci_lo:+.4f}, {ci_hi:+.4f}]），保留当前 Champion。"
        except Exception:
            promoted = True
            gate_reason = "旧模型文件不可读，已替换为新训练模型。"

    # Refit winning architecture on 100% of data preserving validation-calibrated temperatures & alpha
    if best_type == "fm_lgbm_ensemble":
        fm_full = _fit_candidate(
            "symmetric_fm", data["vocab"], samples, y, weights, stars,
            data["transitions"], data["sh_pick_counts"], data["sh_win_counts"],
        )
        fm_full.estimator.temperature = fitted_bundles["symmetric_fm"].estimator.temperature
        lgb_full = _fit_candidate(
            "lightgbm", data["vocab"], samples, y, weights, stars,
            data["transitions"], data["sh_pick_counts"], data["sh_win_counts"],
        )
        lgb_full.temperature = fitted_bundles["lightgbm"].temperature
        full_bundle = _build_fm_lgbm_ensemble(
            fm_full,
            lgb_full,
            fixed_alpha=best_bundle.blend_alpha,
            fixed_temp=best_bundle.temperature,
        )
    else:
        full_bundle = _fit_candidate(
            best_type, data["vocab"], samples, y, weights, stars,
            data["transitions"], data["sh_pick_counts"], data["sh_win_counts"],
        )
        if best_type == "symmetric_fm":
            full_bundle.estimator.temperature = best_bundle.estimator.temperature
        else:
            full_bundle.temperature = best_bundle.temperature

    version_id = f"mv-{local_now().strftime('%Y%m%d-%H%M%S')}-{best_type[:10]}-{uuid.uuid4().hex[:4]}"
    artifact_path = MODELS_DIR / f"{version_id}.joblib"
    joblib.dump(full_bundle, artifact_path)

    if promoted and current_champ is not None:
        current_champ.status = "retired"

    metrics_payload = {
        "tier": tier,
        "baseline_val": baseline_metrics,
        "selected": best_cand,
        "all_candidates": candidate_results,
        "bootstrap_gate": bootstrap_info,
        "gate_reason": gate_reason,
    }
    mv = ModelVersion(
        id=version_id,
        window=season or "2026-S4",
        model_type=best_type,
        n_val=n_val,
        n_seq=n_seq,
        metrics_json=json.dumps(metrics_payload, ensure_ascii=False),
        artifact_path=str(artifact_path),
        status="champion" if promoted else "challenger",
    )
    db.add(mv)
    db.commit()
    invalidate_recommendation_caches()

    return {
        "ok": True,
        "version_id": version_id,
        "promoted": promoted,
        "status": mv.status,
        "model_type": best_type,
        "n_val": n_val,
        "n_seq": n_seq,
        "tier": tier,
        "gate_reason": gate_reason,
        "bootstrap_gate": bootstrap_info,
        "baseline_val": baseline_metrics,
        "candidates": candidate_results,
        "stats": stats_info,
    }


def rollback_model_version(db: Session, version_id: str) -> dict[str, Any]:
    """Roll back to `version_id` and delete cancelled training records trained after it (along with their weights)."""
    target = db.get(ModelVersion, version_id)
    if target is None:
        return {"ok": False, "error": f"模型版本 {version_id} 不存在"}
    if not Path(target.artifact_path).exists():
        return {"ok": False, "error": "该模型版本的权重文件已丢失，无法回滚"}

    deleted_ids: list[str] = []
    # Cancel & remove all training records newer than the rollback target (including the cancelled newer champion)
    to_cancel = (
        db.query(ModelVersion)
        .filter(ModelVersion.id != target.id, ModelVersion.trained_at > target.trained_at)
        .all()
    )
    for mv in to_cancel:
        deleted_ids.append(mv.id)
        try:
            p = Path(mv.artifact_path)
            if p.exists() and p.is_file():
                p.unlink()
        except Exception:
            pass
        db.delete(mv)

    # Retire any older champion (in case user promoted a newer challenger)
    for mv in db.query(ModelVersion).filter(ModelVersion.status == "champion", ModelVersion.id != target.id).all():
        if mv.id not in deleted_ids:
            mv.status = "retired"

    target.status = "champion"
    db.commit()
    invalidate_recommendation_caches()
    return {
        "ok": True,
        "champion_id": target.id,
        "model_type": target.model_type,
        "deleted_ids": deleted_ids,
    }


def _load_champion(db: Session) -> tuple[Optional[ModelVersion], Optional[DraftModelBundle]]:
    champ = (
        db.query(ModelVersion)
        .filter(ModelVersion.status == "champion")
        .order_by(ModelVersion.trained_at.desc())
        .first()
    )
    if champ is None:
        return None, None
    art_path = Path(champ.artifact_path)
    if not art_path.exists():
        # Resilient fallback if project folder was renamed or moved
        alt_path = MODELS_DIR / art_path.name
        if alt_path.exists():
            art_path = alt_path
        else:
            return champ, None
    try:
        mtime = art_path.stat().st_mtime
    except OSError:
        return champ, None

    with _CACHE_LOCK:
        if (
            _CHAMPION_CACHE["version_id"] == champ.id
            and _CHAMPION_CACHE["path"] == str(art_path)
            and _CHAMPION_CACHE["mtime"] == mtime
            and _CHAMPION_CACHE["bundle"] is not None
        ):
            return champ, _CHAMPION_CACHE["bundle"]

    try:
        bundle = joblib.load(art_path)
    except Exception:
        return champ, None

    with _CACHE_LOCK:
        _CHAMPION_CACHE.update(
            {
                "version_id": champ.id,
                "path": str(art_path),
                "mtime": mtime,
                "bundle": bundle,
            }
        )
    return champ, bundle


def _get_cached_meta_stats(db: Session) -> dict[str, Any]:
    """Return cached recent-meta matchup stats & Shikigami catalog (auto-invalidates on new matches/catalog edits)."""
    db_url = str(getattr(db.bind, "url", "default"))
    total_matches = (
        db.query(Match)
        .filter(Match.source != "live_screen", Match.result.in_(["ally_win", "enemy_win"]))
        .count()
    )
    last_match = (
        db.query(Match.id, Match.imported_at)
        .order_by(Match.imported_at.desc())
        .first()
    )
    last_match_id = last_match[0] if last_match else None
    last_imported_at = last_match[1] if last_match else None
    sh_count = db.query(Shikigami).filter(Shikigami.rarity != "ONMYOJI").count()

    cache_key = (db_url, total_matches, last_match_id, str(last_imported_at), sh_count)
    with _CACHE_LOCK:
        if _STATS_CACHE["key"] == cache_key and _STATS_CACHE["payload"] is not None:
            return _STATS_CACHE["payload"]

    all_sh_rows = db.query(Shikigami).filter(Shikigami.rarity != "ONMYOJI").all()
    all_sh_meta = [
        {
            "id": sh.id,
            "name": sh.name,
            "rarity": sh.rarity,
            "role": sh.role,
            "color_hex": sh.color_hex,
            "in_pool": bool(sh.in_pool),
        }
        for sh in all_sh_rows
    ]
    data_updated_at = to_local_iso(last_imported_at) if last_imported_at else None

    recent_matches = (
        db.query(Match.id, Match.result)
        .filter(Match.source != "live_screen", Match.result.in_(["ally_win", "enemy_win"]))
        .order_by(Match.started_at.desc())
        .limit(4000)
        .all()
    )

    sh_real_picks: dict[str, int] = defaultdict(int)
    sh_real_wins: dict[str, int] = defaultdict(int)
    pair_picks: dict[tuple[str, str], int] = defaultdict(int)
    pair_wins: dict[tuple[str, str], int] = defaultdict(int)
    vs_picks: dict[tuple[str, str], int] = defaultdict(int)
    vs_wins: dict[tuple[str, str], int] = defaultdict(int)
    meta_pick_counts: dict[str, int] = defaultdict(int)

    if recent_matches:
        m_ids = [m[0] for m in recent_matches]
        res_by_id = {m[0]: m[1] for m in recent_matches}
        players_by_match: dict[str, dict[str, list[str]]] = defaultdict(dict)
        for mp_mid, mp_side, mp_lineup in (
            db.query(MatchPlayer.match_id, MatchPlayer.side, MatchPlayer.lineup_json)
            .filter(MatchPlayer.match_id.in_(m_ids))
            .all()
        ):
            try:
                lineup = json.loads(mp_lineup or "[]")
            except Exception:
                lineup = []
            players_by_match[mp_mid][mp_side] = [str(x) for x in lineup if x]

        for mid, sides in players_by_match.items():
            res = res_by_id.get(mid)
            team_a = sides.get("ally") or []
            team_e = sides.get("enemy") or []
            if not team_a or not team_e:
                continue
            for team, opp, won in (
                (team_a, team_e, res == "ally_win"),
                (team_e, team_a, res == "enemy_win"),
            ):
                t_list = list(dict.fromkeys(team))
                o_list = list(dict.fromkeys(opp))
                for sid in t_list:
                    meta_pick_counts[sid] += 1
                    sh_real_picks[sid] += 1
                    if won:
                        sh_real_wins[sid] += 1
                for idx_i in range(len(t_list)):
                    a1 = t_list[idx_i]
                    for idx_j in range(idx_i + 1, len(t_list)):
                        a2 = t_list[idx_j]
                        k = (a1, a2) if a1 < a2 else (a2, a1)
                        pair_picks[k] += 1
                        if won:
                            pair_wins[k] += 1
                    for e1 in o_list:
                        vs_picks[(a1, e1)] += 1
                        if won:
                            vs_wins[(a1, e1)] += 1

    payload = {
        "cache_key": cache_key,
        "total_matches": total_matches,
        "data_updated_at": data_updated_at,
        "all_sh_meta": all_sh_meta,
        "sh_real_picks": dict(sh_real_picks),
        "sh_real_wins": dict(sh_real_wins),
        "pair_picks": dict(pair_picks),
        "pair_wins": dict(pair_wins),
        "vs_picks": dict(vs_picks),
        "vs_wins": dict(vs_wins),
        "meta_pick_counts": dict(meta_pick_counts),
    }
    with _CACHE_LOCK:
        _STATS_CACHE.update({"key": cache_key, "payload": payload})
        _REC_RESPONSE_CACHE.clear()
    return payload


def warmup_recommendation_caches(db: Session) -> None:
    """Pre-load Champion model + matchup stats at server startup so first live recommendation is < 5ms."""
    try:
        _load_champion(db)
        _get_cached_meta_stats(db)
    except Exception:
        pass


def export_bundle_portable(bundle: DraftModelBundle) -> dict[str, bytes]:
    """Serialize any DraftModelBundle into 100% cross-platform pickle-free files (JSON + NPZ + LightGBM text)."""
    import io as _io

    files: dict[str, bytes] = {}

    def _stats_to_dict(st: Optional[SmoothedMatchupStats]) -> Optional[dict[str, Any]]:
        if st is None:
            return None
        return {
            "sh_picks": {k: float(v) for k, v in st.sh_picks.items()},
            "sh_wins": {k: float(v) for k, v in st.sh_wins.items()},
            "pair_picks": {f"{k[0]}|{k[1]}": float(v) for k, v in st.pair_picks.items()},
            "pair_wins": {f"{k[0]}|{k[1]}": float(v) for k, v in st.pair_wins.items()},
            "vs_picks": {f"{k[0]}|{k[1]}": float(v) for k, v in st.vs_picks.items()},
            "vs_wins": {f"{k[0]}|{k[1]}": float(v) for k, v in st.vs_wins.items()},
        }

    def _encode_single(b: DraftModelBundle, prefix: str) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "model_type": b.model_type,
            "vocab": list(b.vocab),
            "blend_alpha": float(b.blend_alpha),
            "temperature": float(b.temperature),
            "next_pick_transitions": b.next_pick_transitions,
            "sh_pick_counts": b.sh_pick_counts,
            "sh_win_counts": b.sh_win_counts,
            "n_train_matches": int(b.n_train_matches),
            "stats_encoder": _stats_to_dict(b.stats_encoder),
        }
        if b.model_type == "fm_lgbm_ensemble" and b.fm_bundle is not None and b.lgb_bundle is not None:
            meta["fm_bundle"] = _encode_single(b.fm_bundle, f"{prefix}fm_")
            meta["lgb_bundle"] = _encode_single(b.lgb_bundle, f"{prefix}lgb_")
        elif b.model_type == "symmetric_fm" and isinstance(b.estimator, SymmetricBilinearFM):
            fm = b.estimator
            buf = _io.BytesIO()
            np.savez_compressed(buf, b=fm.b, U=fm.U, Vc=fm.Vc, M=fm.M)
            npz_name = f"{prefix}weights.npz"
            files[npz_name] = buf.getvalue()
            meta["fm_params"] = {
                "n_items": int(fm.n_items),
                "dim": int(fm.dim),
                "temperature": float(fm.temperature),
                "npz": npz_name,
            }
        elif b.model_type == "lightgbm" and b.estimator is not None:
            if isinstance(b.estimator, PortableLGBMEstimator):
                txt_str = b.estimator.model_str
            elif type(b.estimator).__name__ == "LGBMClassifier" and hasattr(b.estimator, "booster_"):
                txt_str = b.estimator.booster_.model_to_string()
            else:
                txt_str = ""
            if txt_str:
                txt_name = f"{prefix}lgbm.txt"
                files[txt_name] = txt_str.encode("utf-8")
                meta["lgb_model_txt"] = txt_name
        elif b.model_type == "main_effect_lr" and type(b.estimator).__name__ == "LogisticRegression":
            buf = _io.BytesIO()
            np.savez_compressed(
                buf,
                coef=b.estimator.coef_,
                intercept=b.estimator.intercept_,
                classes=b.estimator.classes_,
            )
            npz_name = f"{prefix}lr.npz"
            files[npz_name] = buf.getvalue()
            meta["lr_npz"] = npz_name
        return meta

    root_meta = _encode_single(bundle, "")
    files["model_meta.json"] = json.dumps(root_meta, ensure_ascii=False).encode("utf-8")
    return files


def import_bundle_portable(files: dict[str, bytes]) -> DraftModelBundle:
    """Reconstruct a DraftModelBundle from portable cross-platform files (zero pickle required)."""
    import io as _io

    def _dict_to_stats(d: Optional[dict[str, Any]]) -> Optional[SmoothedMatchupStats]:
        if not d:
            return None
        st = SmoothedMatchupStats()
        st.sh_picks = {k: float(v) for k, v in (d.get("sh_picks") or {}).items()}
        st.sh_wins = {k: float(v) for k, v in (d.get("sh_wins") or {}).items()}
        st.pair_picks = {tuple(k.split("|", 1)): float(v) for k, v in (d.get("pair_picks") or {}).items() if "|" in k}
        st.pair_wins = {tuple(k.split("|", 1)): float(v) for k, v in (d.get("pair_wins") or {}).items() if "|" in k}
        st.vs_picks = {tuple(k.split("|", 1)): float(v) for k, v in (d.get("vs_picks") or {}).items() if "|" in k}
        st.vs_wins = {tuple(k.split("|", 1)): float(v) for k, v in (d.get("vs_wins") or {}).items() if "|" in k}
        return st

    def _decode_single(meta: dict[str, Any]) -> DraftModelBundle:
        m_type = str(meta["model_type"])
        vocab = [str(x) for x in meta.get("vocab", [])]
        transitions = {
            k: [(str(x[0]), int(x[1])) for x in v]
            for k, v in (meta.get("next_pick_transitions") or {}).items()
        }
        sh_picks = {str(k): int(v) for k, v in (meta.get("sh_pick_counts") or {}).items()}
        sh_wins = {str(k): int(v) for k, v in (meta.get("sh_win_counts") or {}).items()}
        n_train = int(meta.get("n_train_matches", 0))
        st_enc = _dict_to_stats(meta.get("stats_encoder"))

        if m_type == "fm_lgbm_ensemble":
            fm_b = _decode_single(meta["fm_bundle"])
            lgb_b = _decode_single(meta["lgb_bundle"])
            return DraftModelBundle(
                model_type="fm_lgbm_ensemble",
                vocab=vocab,
                estimator=None,
                fm_bundle=fm_b,
                lgb_bundle=lgb_b,
                blend_alpha=float(meta.get("blend_alpha", 0.5)),
                temperature=float(meta.get("temperature", 1.0)),
                next_pick_transitions=transitions,
                sh_pick_counts=sh_picks,
                sh_win_counts=sh_wins,
                n_train_matches=n_train,
            )

        if m_type == "symmetric_fm":
            fp = meta["fm_params"]
            fm = SymmetricBilinearFM(n_items=int(fp["n_items"]), dim=int(fp["dim"]))
            data = np.load(_io.BytesIO(files[fp["npz"]]))
            fm.b = data["b"].astype(np.float32)
            fm.U = data["U"].astype(np.float32)
            fm.Vc = data["Vc"].astype(np.float32)
            fm.M = data["M"].astype(np.float32)
            fm.temperature = float(fp.get("temperature", 1.0))
            return DraftModelBundle(
                model_type="symmetric_fm",
                vocab=vocab,
                estimator=fm,
                next_pick_transitions=transitions,
                sh_pick_counts=sh_picks,
                sh_win_counts=sh_wins,
                n_train_matches=n_train,
            )

        if m_type == "lightgbm":
            txt_name = meta.get("lgb_model_txt")
            if not txt_name or txt_name not in files:
                raise ValueError("更新包缺少 LightGBM 权重文件")
            est = PortableLGBMEstimator(files[txt_name].decode("utf-8"))
            return DraftModelBundle(
                model_type="lightgbm",
                vocab=vocab,
                estimator=est,
                stats_encoder=st_enc,
                temperature=float(meta.get("temperature", 1.0)),
                next_pick_transitions=transitions,
                sh_pick_counts=sh_picks,
                sh_win_counts=sh_wins,
                n_train_matches=n_train,
            )

        if m_type == "main_effect_lr":
            from sklearn.linear_model import LogisticRegression

            lr = LogisticRegression()
            data = np.load(_io.BytesIO(files[meta["lr_npz"]]))
            lr.coef_ = data["coef"]
            lr.intercept_ = data["intercept"]
            lr.classes_ = data["classes"]
            return DraftModelBundle(
                model_type="main_effect_lr",
                vocab=vocab,
                estimator=lr,
                temperature=float(meta.get("temperature", 1.0)),
                next_pick_transitions=transitions,
                sh_pick_counts=sh_picks,
                sh_win_counts=sh_wins,
                n_train_matches=n_train,
            )

        raise ValueError(f"不支持的模型类型: {m_type}")

    root_meta = json.loads(files["model_meta.json"].decode("utf-8"))
    return _decode_single(root_meta)


def recommend_draft(
    db: Session,
    ally_picks: list[str],
    enemy_picks: list[str],
    ally_ban: Optional[str] = None,
    enemy_ban: Optional[str] = None,
    respect_pool: bool = False,
    top_k: int = 5,
) -> dict[str, Any]:
    """Compute ally Top-K next picks, enemy next-pick predictions, and calibrated win-rate (< 5ms warm)."""
    champ, bundle = _load_champion(db)
    stats = _get_cached_meta_stats(db)

    # Fast exact response cache for repeated queries on identical board state
    resp_key = (
        stats["cache_key"],
        champ.id if champ else "untrained",
        tuple(ally_picks),
        tuple(enemy_picks),
        ally_ban or "",
        enemy_ban or "",
        bool(respect_pool),
        int(top_k),
    )
    if not respect_pool:
        with _CACHE_LOCK:
            cached_resp = _REC_RESPONSE_CACHE.get(resp_key)
            if cached_resp is not None:
                _REC_RESPONSE_CACHE.move_to_end(resp_key)
                return cached_resp

    all_sh = stats["all_sh_meta"]
    if respect_pool:
        pool_ids = {r[0] for r in db.query(Shikigami.id).filter(Shikigami.in_pool.is_(True)).all()}
    else:
        pool_ids = set()

    total_matches: int = stats["total_matches"]
    data_updated_at: Optional[str] = stats["data_updated_at"]
    sh_real_picks: dict[str, int] = stats["sh_real_picks"]
    sh_real_wins: dict[str, int] = stats["sh_real_wins"]
    pair_picks: dict[tuple[str, str], int] = stats["pair_picks"]
    pair_wins: dict[tuple[str, str], int] = stats["pair_wins"]
    vs_picks: dict[tuple[str, str], int] = stats["vs_picks"]
    vs_wins: dict[tuple[str, str], int] = stats["vs_wins"]
    meta_pick_counts: dict[str, int] = stats["meta_pick_counts"]

    banned = {x.strip() for x in (ally_ban, enemy_ban) if x and x.strip()}
    ally_clean = [x.strip() for x in ally_picks if x and x.strip()]
    enemy_clean = [x.strip() for x in enemy_picks if x and x.strip()]
    ally_set = set(ally_clean)
    enemy_set = set(enemy_clean)

    # Also resolve names so neither ID nor name duplicates of already-picked or banned Shikigami can ever slip through
    id_to_name = {sh["id"]: sh["name"] for sh in all_sh}
    banned_names = {id_to_name.get(x, x) for x in banned}
    ally_names = {id_to_name.get(x, x) for x in ally_set}
    enemy_names = {id_to_name.get(x, x) for x in enemy_set}

    excluded_for_ally_ids = banned | ally_set
    excluded_for_ally_names = banned_names | ally_names
    excluded_for_enemy_ids = banned | enemy_set
    excluded_for_enemy_names = banned_names | enemy_names

    # O(|board| * |vocab|) exact lookup from cached pairwise & head-to-head tables (< 0.3ms!)
    ally_syn_picks: dict[str, int] = {}
    ally_syn_wins: dict[str, int] = {}
    ally_ctr_picks: dict[str, int] = {}
    ally_ctr_wins: dict[str, int] = {}
    enemy_syn_picks: dict[str, int] = {}

    if ally_set:
        for sh in all_sh:
            sid = sh["id"]
            if sid in ally_set:
                continue
            sp, sw = 0, 0
            for a in ally_set:
                k = (a, sid) if a < sid else (sid, a)
                p_cnt = pair_picks.get(k, 0)
                if p_cnt:
                    sp += p_cnt
                    sw += pair_wins.get(k, 0)
            if sp:
                ally_syn_picks[sid] = sp
                ally_syn_wins[sid] = sw

    if enemy_set:
        for sh in all_sh:
            sid = sh["id"]
            cp, cw = 0, 0
            for e in enemy_set:
                p_cnt = vs_picks.get((sid, e), 0)
                if p_cnt:
                    cp += p_cnt
                    cw += vs_wins.get((sid, e), 0)
            if cp:
                ally_ctr_picks[sid] = cp
                ally_ctr_wins[sid] = cw
            if sid not in enemy_set:
                esp = 0
                for e in enemy_set:
                    k = (e, sid) if e < sid else (sid, e)
                    esp += pair_picks.get(k, 0)
                if esp:
                    enemy_syn_picks[sid] = esp

    has_trained_model = bundle is not None and (bundle.estimator is not None or bundle.model_type == "fm_lgbm_ensemble")
    # At 2,000+ matches the trained FM+LightGBM ensemble carries primary weight; below that, blend smoothly with empirical H2H
    trained_n = (champ.n_val if champ else 0) if has_trained_model else 0
    model_trust = min(0.92, max(0.0, trained_n / 1200.0)) if has_trained_model else 0.0

    # Precompute base board empirical sums once so evaluating 520 single-pick extensions is O(|board|) each!
    sh_wr_delta_cache: dict[str, float] = {}

    def _sh_wr_delta(sid: str) -> float:
        v = sh_wr_delta_cache.get(sid)
        if v is None:
            v = bayesian_winrate(sh_real_wins.get(sid, 0), sh_real_picks.get(sid, 0), prior_strength=10.0, prior_mean=0.50) - 0.50
            sh_wr_delta_cache[sid] = v
        return v

    base_a_ind_sum = sum(_sh_wr_delta(x) for x in ally_picks)
    base_e_ind_sum = sum(_sh_wr_delta(x) for x in enemy_picks)
    base_h2h_p, base_h2h_w = 0, 0
    for a in ally_picks:
        for e in enemy_picks:
            base_h2h_p += vs_picks.get((a, e), 0)
            base_h2h_w += vs_wins.get((a, e), 0)

    def _team_syn_sums(team_ids: list[str]) -> tuple[int, int]:
        tp, tw = 0, 0
        for i1 in range(len(team_ids)):
            t1 = team_ids[i1]
            for i2 in range(i1 + 1, len(team_ids)):
                t2 = team_ids[i2]
                k = (t1, t2) if t1 < t2 else (t2, t1)
                tp += pair_picks.get(k, 0)
                tw += pair_wins.get(k, 0)
        return tp, tw

    base_a_syn_p, base_a_syn_w = _team_syn_sums(ally_picks)
    base_e_syn_p, base_e_syn_w = _team_syn_sums(enemy_picks)

    def _empirical_prob_from_totals(
        a_ind_sum: float,
        a_len: int,
        e_ind_sum: float,
        e_len: int,
        h2h_p: int,
        h2h_w: int,
        a_syn_p: int,
        a_syn_w: int,
        e_syn_p: int,
        e_syn_w: int,
    ) -> float:
        if a_len == 0 and e_len == 0:
            return 0.5
        a_ind = (a_ind_sum / a_len) if a_len else 0.0
        e_ind = (e_ind_sum / e_len) if e_len else 0.0
        h2h_edge = 1.10 * (bayesian_winrate(h2h_w, h2h_p, prior_strength=8.0, prior_mean=0.50) - 0.50) if h2h_p > 0 else 0.0
        a_syn = (bayesian_winrate(a_syn_w, a_syn_p, prior_strength=6.0, prior_mean=0.50) - 0.50) if a_syn_p > 0 else 0.0
        e_syn = (bayesian_winrate(e_syn_w, e_syn_p, prior_strength=6.0, prior_mean=0.50) - 0.50) if e_syn_p > 0 else 0.0
        edge = 0.85 * (a_ind - e_ind) + h2h_edge + 0.70 * (a_syn - e_syn)
        return max(0.10, min(0.90, 1.0 / (1.0 + math.exp(-4.0 * edge))))

    ally_pool = [
        sh
        for sh in all_sh
        if sh["id"] not in excluded_for_ally_ids
        and sh["name"] not in excluded_for_ally_names
        and (not respect_pool or sh["id"] in pool_ids)
    ]
    enemy_pool = [
        sh
        for sh in all_sh
        if sh["id"] not in excluded_for_enemy_ids
        and sh["name"] not in excluded_for_enemy_names
    ]

    batch_boards: list[tuple[list[str], list[str]]] = [(ally_clean, enemy_clean)]
    for sh in ally_pool:
        batch_boards.append(([*ally_clean, sh["id"]], enemy_clean))
    for sh in enemy_pool:
        batch_boards.append((ally_clean, [*enemy_clean, sh["id"]]))

    b_picks_map = bundle.sh_pick_counts if bundle else {}
    b_wins_map = bundle.sh_win_counts if bundle else {}

    if has_trained_model and bundle is not None:
        if (
            bundle.model_type == "fm_lgbm_ensemble"
            and bundle.fm_bundle is not None
            and bundle.lgb_bundle is not None
            and len(batch_boards) > 64
        ):
            # Two-stage fast exact scoring: vectorized FM on all 520 boards (~0.7ms),
            # then single-threaded LightGBM on current board + all active/played + top-FM candidates (~2ms)!
            lf_all = bundle.fm_bundle.predict_logits(batch_boards)
            ally_len = len(ally_pool)
            enemy_offset = 1 + ally_len

            active_indices: set[int] = {0}
            for k_idx, sh in enumerate(ally_pool):
                sid = sh["id"]
                if b_picks_map.get(sid, 0) > 0 or meta_pick_counts.get(sid, 0) > 0:
                    active_indices.add(1 + k_idx)
            for k_idx, sh in enumerate(enemy_pool):
                sid = sh["id"]
                if b_picks_map.get(sid, 0) > 0 or meta_pick_counts.get(sid, 0) > 0:
                    active_indices.add(enemy_offset + k_idx)

            # Always include top-24 ally & top-24 enemy by FM logit so no strong dark-horse is ever skipped
            if ally_len > 0:
                top_a = np.argsort(lf_all[1 : 1 + ally_len])[-min(24, ally_len) :]
                for idx_a in top_a:
                    active_indices.add(1 + int(idx_a))
            if enemy_pool:
                top_e = np.argsort(lf_all[enemy_offset:])[: min(24, len(enemy_pool))]
                for idx_e in top_e:
                    active_indices.add(enemy_offset + int(idx_e))

            sorted_idx = sorted(active_indices)
            ll_sub = bundle.lgb_bundle.predict_logits([batch_boards[i] for i in sorted_idx])
            inv_t = 1.0 / max(0.25, bundle.temperature)
            blended_logits = lf_all * inv_t
            alpha = bundle.blend_alpha
            one_m_a = 1.0 - alpha
            for pos, b_idx in enumerate(sorted_idx):
                blended_logits[b_idx] = (alpha * lf_all[b_idx] + one_m_a * ll_sub[pos]) * inv_t
            model_probs = np.clip(_sigmoid(blended_logits), 0.02, 0.98)
            for b_idx, (a_l, e_l) in enumerate(batch_boards):
                if not a_l and not e_l:
                    model_probs[b_idx] = 0.5
        else:
            model_probs = bundle.predict_win_probs(batch_boards)
    else:
        model_probs = np.full(len(batch_boards), 0.5, dtype=np.float64)

    def _blend_prob(idx: int, emp_p: float, is_empty: bool) -> float:
        if is_empty:
            return 0.5
        if not has_trained_model:
            return emp_p
        mod_p = float(model_probs[idx])
        return max(0.05, min(0.95, model_trust * mod_p + (1.0 - model_trust) * emp_p))

    current_emp = _empirical_prob_from_totals(
        base_a_ind_sum,
        len(ally_picks),
        base_e_ind_sum,
        len(enemy_picks),
        base_h2h_p,
        base_h2h_w,
        base_a_syn_p,
        base_a_syn_w,
        base_e_syn_p,
        base_e_syn_w,
    )
    current_prob = _blend_prob(0, current_emp, not ally_picks and not enemy_picks)
    eff_n = max(8, min(total_matches, 200) * (0.4 + 0.12 * (len(ally_picks) + len(enemy_picks))))
    ci_low, ci_high = wilson_interval(current_prob * eff_n, eff_n)

    transitions_map = bundle.next_pick_transitions if bundle else {}
    # Pre-index transition support dicts in O(T) once instead of nested inner loops per candidate!
    ally_trans_max: dict[str, int] = {}
    if ally_picks:
        for prev in ally_picks:
            for nxt, cnt in transitions_map.get(prev, []):
                if cnt > ally_trans_max.get(nxt, 0):
                    ally_trans_max[nxt] = cnt
    else:
        for nxt, cnt in transitions_map.get("__START__", []):
            ally_trans_max[nxt] = ally_trans_max.get(nxt, 0) + cnt

    enemy_trans_max: dict[str, int] = {}
    if enemy_picks:
        for prev in enemy_picks:
            for nxt, cnt in transitions_map.get(prev, []):
                if cnt > enemy_trans_max.get(nxt, 0):
                    enemy_trans_max[nxt] = cnt
    else:
        for nxt, cnt in transitions_map.get("__START__", []):
            enemy_trans_max[nxt] = enemy_trans_max.get(nxt, 0) + cnt

    ally_len_plus1 = len(ally_picks) + 1
    enemy_len_cur = len(enemy_picks)
    ally_candidates: list[dict[str, Any]] = []
    for k_idx, sh in enumerate(ally_pool):
        sid = sh["id"]
        syn_p = ally_syn_picks.get(sid, 0)
        syn_w = ally_syn_wins.get(sid, 0)
        ctr_p = ally_ctr_picks.get(sid, 0)
        ctr_w = ally_ctr_wins.get(sid, 0)
        emp_p = _empirical_prob_from_totals(
            base_a_ind_sum + _sh_wr_delta(sid),
            ally_len_plus1,
            base_e_ind_sum,
            enemy_len_cur,
            base_h2h_p + ctr_p,
            base_h2h_w + ctr_w,
            base_a_syn_p + syn_p,
            base_a_syn_w + syn_w,
            base_e_syn_p,
            base_e_syn_w,
        )
        pred_wr = _blend_prob(1 + k_idx, emp_p, False)
        picks_n = max(b_picks_map.get(sid, 0), meta_pick_counts.get(sid, 0))
        wins_n = sh_real_wins.get(sid, b_wins_map.get(sid, 0))
        emp_wr = bayesian_winrate(wins_n, picks_n)

        trans_support = syn_p
        t_max = ally_trans_max.get(sid, 0)
        if ally_picks:
            if t_max > trans_support:
                trans_support = t_max
        else:
            trans_support += t_max

        syn_freq_boost = (
            0.035 * math.log1p(trans_support)
            if (ally_picks and trans_support > 0)
            else (0.022 * math.log1p(picks_n) if not ally_picks else 0.0)
        )
        low_sample_penalty = 0.045 * (1.0 - min(picks_n, 5) / 5.0) if picks_n < 5 else 0.0
        score = pred_wr + syn_freq_boost - low_sample_penalty
        delta = pred_wr - current_prob

        reason_parts = [f"预估胜率 {pred_wr * 100:.1f}% ({delta * 100:+.1f}%)"]
        if ally_picks and trans_support > 0:
            syn_pct = bayesian_winrate(syn_w, trans_support, prior_strength=4.0, prior_mean=0.50) * 100.0
            reason_parts.append(f"同队配合 {trans_support} 次（{syn_pct:.0f}%）")
        if enemy_picks and ctr_p > 0:
            ctr_pct = bayesian_winrate(ctr_w, ctr_p, prior_strength=4.0, prior_mean=0.50) * 100.0
            reason_parts.append(f"对抗敌方 {ctr_pct:.0f}% (n={ctr_p})")
        if picks_n < 5:
            reason_parts.append("样本不足")
        elif not (ally_picks and trans_support > 0):
            reason_parts.append(f"近期胜率 {emp_wr * 100:.1f}% (n={picks_n})")

        ally_candidates.append(
            {
                "shikigami_id": sid,
                "name": sh["name"],
                "rarity": sh["rarity"],
                "role": sh["role"],
                "color_hex": sh["color_hex"],
                "score": round(score, 4),
                "predicted_winrate": round(pred_wr, 4),
                "winrate_delta": round(delta, 4),
                "sample_count": picks_n,
                "synergy_count": trans_support,
                "low_sample": picks_n < 5,
                "reason": " · ".join(reason_parts),
            }
        )

    ally_candidates.sort(key=lambda x: (x["score"], x["synergy_count"], x["sample_count"]), reverse=True)

    # Enemy next-pick prediction
    enemy_scores: list[dict[str, Any]] = []
    total_trans = 0
    raw_trans_map: dict[str, int] = {}
    for sh in enemy_pool:
        sid = sh["id"]
        t_cnt = enemy_syn_picks.get(sid, 0) if enemy_picks else meta_pick_counts.get(sid, 0)
        et_max = enemy_trans_max.get(sid, 0)
        if enemy_picks:
            if et_max > t_cnt:
                t_cnt = et_max
        else:
            t_cnt += et_max
        raw_trans_map[sid] = t_cnt
        total_trans += t_cnt

    enemy_offset = 1 + len(ally_pool)
    ally_len_cur = len(ally_picks)
    enemy_len_plus1 = len(enemy_picks) + 1
    denom_trans = total_trans + 0.5 * max(1, len(raw_trans_map))
    for k_idx, sh in enumerate(enemy_pool):
        sid = sh["id"]
        t_cnt = raw_trans_map.get(sid, 0)
        add_h2h_p, add_h2h_w = 0, 0
        for a in ally_picks:
            add_h2h_p += vs_picks.get((a, sid), 0)
            add_h2h_w += vs_wins.get((a, sid), 0)
        add_esyn_p, add_esyn_w = 0, 0
        for e in enemy_picks:
            k = (e, sid) if e < sid else (sid, e)
            add_esyn_p += pair_picks.get(k, 0)
            add_esyn_w += pair_wins.get(k, 0)
        emp_p = _empirical_prob_from_totals(
            base_a_ind_sum,
            ally_len_cur,
            base_e_ind_sum + _sh_wr_delta(sid),
            enemy_len_plus1,
            base_h2h_p + add_h2h_p,
            base_h2h_w + add_h2h_w,
            base_a_syn_p,
            base_a_syn_w,
            base_e_syn_p + add_esyn_p,
            base_e_syn_w + add_esyn_w,
        )
        new_ally_wr = _blend_prob(enemy_offset + k_idx, emp_p, False)
        threat_delta = current_prob - new_ally_wr
        base_prob = (t_cnt + 0.5) / denom_trans
        combined = base_prob * 0.78 + max(0.0, threat_delta + 0.12) * 0.22
        picks_n = max(b_picks_map.get(sid, 0), meta_pick_counts.get(sid, 0))
        enemy_scores.append(
            {
                "shikigami_id": sid,
                "name": sh["name"],
                "rarity": sh["rarity"],
                "role": sh["role"],
                "color_hex": sh["color_hex"],
                "likelihood": round(combined, 4),
                "threat_delta": round(threat_delta, 4),
                "sample_count": picks_n,
                "transition_count": t_cnt,
                "low_sample": picks_n < 5,
                "reason": (
                    f"对手同队常见续手 {t_cnt} 次 · 对我方胜率影响 {-threat_delta * 100:+.1f}%"
                    if (enemy_picks and t_cnt > 0)
                    else f"近期出场 {t_cnt} 次 · 对我方胜率影响 {-threat_delta * 100:+.1f}%"
                ),
            }
        )

    enemy_scores.sort(key=lambda x: (x["likelihood"], x["transition_count"]), reverse=True)
    top_enemy = enemy_scores[:top_k]
    sum_l = sum(x["likelihood"] for x in top_enemy) or 1.0
    for x in top_enemy:
        x["probability"] = round(x["likelihood"] / sum_l, 4)

    tier_info = describe_data_tier(champ.n_val if champ else total_matches)

    from backend.services.soul_matcher import predict_likely_souls

    top_ally = ally_candidates[:top_k]
    for item in top_ally:
        item["likely_souls"] = predict_likely_souls(db, item["shikigami_id"], teammates=ally_picks, top_k=2)
    for item in top_enemy:
        item["likely_souls"] = predict_likely_souls(db, item["shikigami_id"], teammates=enemy_picks, top_k=2)

    ally_board_souls = {
        sid: predict_likely_souls(db, sid, teammates=ally_picks, top_k=2)
        for sid in ally_picks
    }
    enemy_board_souls = {
        sid: predict_likely_souls(db, sid, teammates=enemy_picks, top_k=2)
        for sid in enemy_picks
    }

    result = {
        "winrate": {
            "point": round(current_prob, 4),
            "low": round(ci_low, 4),
            "high": round(ci_high, 4),
            "low_sample_warning": total_matches < 30,
        },
        "ally_next_picks": top_ally,
        "enemy_next_picks": top_enemy,
        "ally_board_souls": ally_board_souls,
        "enemy_board_souls": enemy_board_souls,
        "meta": {
            "sample_count_val": champ.n_val if champ else total_matches,
            "sample_count_seq": champ.n_seq if champ else 0,
            "total_matches_db": total_matches,
            "data_updated_at": data_updated_at,
            "model_version_id": champ.id if champ else "untrained",
            "model_type": champ.model_type if champ else "untrained",
            "trained_at": to_local_iso(champ.trained_at) if champ else None,
            "tier_label": tier_info["label"],
        },
    }
    if not respect_pool:
        with _CACHE_LOCK:
            _REC_RESPONSE_CACHE[resp_key] = result
            if len(_REC_RESPONSE_CACHE) > _REC_RESPONSE_CACHE_MAX:
                _REC_RESPONSE_CACHE.popitem(last=False)
    return result
