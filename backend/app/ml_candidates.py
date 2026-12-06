"""Candidate regressors for delay prediction: ExtraTrees, XGBoost and a deep neural network.

Every trainer takes the sparse one-hot feature matrices produced by ``app.ml`` and
returns ``(predictor, history)``. A predictor only needs ``predict(csr_matrix)``, so
the serving code does not depend on which family won. The neural network is trained
with PyTorch but stored as plain NumPy weights, so the API can serve it without
importing PyTorch.
"""

import logging
import os
import time
from dataclasses import dataclass, field

import numpy as np
from sklearn.ensemble import ExtraTreesRegressor
from sklearn.preprocessing import StandardScaler

logger = logging.getLogger("app.ml.training")

SEED = 42

# Hyperparameter grids. The best configuration of each family is chosen by its
# MAE on the validation window; the held-out test window is never used for tuning.
EXTRA_TREES_PARAMS = {"n_estimators": 80, "min_samples_leaf": 10, "max_depth": 18}
XGB_GRID = [
    {"max_depth": 4, "learning_rate": 0.05, "min_child_weight": 5},
    {"max_depth": 6, "learning_rate": 0.05, "min_child_weight": 10},
    {"max_depth": 8, "learning_rate": 0.03, "min_child_weight": 20},
]
XGB_MAX_ROUNDS = 1500
XGB_EARLY_STOPPING_ROUNDS = 50
# One network size: 512-256-128 was the best of three sizes on the data of 2026-12-04.
DNN_GRID = [
    {"hidden": (512, 256, 128), "dropout": 0.3, "lr": 5e-4, "weight_decay": 1e-3},
]
DNN_MAX_EPOCHS = 60
DNN_PATIENCE = 10
DNN_BATCH_SIZE = 512
# Targets are divided by this value so the network works with numbers near 1.
# The Huber loss is therefore expressed in units of 100 s with delta = 1 (100 s).
DNN_TARGET_SCALE = 100.0
DNN_HUBER_DELTA = 1.0


@dataclass
class Trained:
    """A fitted predictor with the details reported in the evaluation."""

    kind: str
    predictor: object
    params: dict
    seconds: float
    history: list[dict] = field(default_factory=list)
    extra: dict = field(default_factory=dict)


class NumpyMLP:
    """Feed-forward ReLU network evaluated with NumPy (inference only)."""

    def __init__(self, scaler: StandardScaler, weights: list, biases: list, target_scale: float):
        self.scaler = scaler
        self.weights = weights
        self.biases = biases
        self.target_scale = target_scale

    def predict(self, matrix) -> np.ndarray:
        scaled = self.scaler.transform(matrix)
        outputs = []
        for start in range(0, scaled.shape[0], 4096):
            activation = scaled[start : start + 4096].toarray().astype(np.float32)
            last = len(self.weights) - 1
            for index, (weight, bias) in enumerate(zip(self.weights, self.biases, strict=True)):
                activation = activation @ weight + bias
                if index < last:
                    activation = np.maximum(activation, 0.0)
            outputs.append(activation[:, 0])
        return np.concatenate(outputs).astype(np.float64) * self.target_scale


def train_extra_trees(x_train, y_train, _x_val, _y_val) -> Trained:
    started = time.perf_counter()
    model = ExtraTreesRegressor(
        **EXTRA_TREES_PARAMS, max_features="sqrt", random_state=SEED, n_jobs=1
    )
    model.fit(x_train, y_train)
    return Trained(
        "extra_trees", model, dict(EXTRA_TREES_PARAMS), time.perf_counter() - started
    )


def train_xgboost(x_train, y_train, x_val, y_val, params: dict) -> Trained:
    from xgboost import XGBRegressor

    started = time.perf_counter()
    model = XGBRegressor(
        objective="reg:absoluteerror",
        eval_metric="mae",
        n_estimators=XGB_MAX_ROUNDS,
        early_stopping_rounds=XGB_EARLY_STOPPING_ROUNDS,
        subsample=0.8,
        colsample_bytree=0.8,
        tree_method="hist",
        n_jobs=os.cpu_count() or 1,
        random_state=SEED,
        **params,
    )
    model.fit(x_train, y_train, eval_set=[(x_train, y_train), (x_val, y_val)], verbose=False)
    curves = model.evals_result()
    train_curve = curves["validation_0"]["mae"]
    val_curve = curves["validation_1"]["mae"]
    history = [
        {"round": index + 1, "train_mae_seconds": train_curve[index], "val_mae_seconds": val_curve[index]}
        for index in range(len(val_curve))
    ]
    return Trained(
        "xgboost",
        model,
        dict(params),
        time.perf_counter() - started,
        history,
        {"best_iteration": int(model.best_iteration) + 1, "rounds_run": len(val_curve)},
    )


def _eval_in_chunks(network, features, torch, chunk: int = 8192) -> np.ndarray:
    network.eval()
    outputs = []
    with torch.no_grad():
        for start in range(0, features.shape[0], chunk):
            batch = torch.from_numpy(features[start : start + chunk].toarray())
            outputs.append(network(batch).squeeze(1).numpy())
    return np.concatenate(outputs)


def train_dnn(x_train, y_train, x_val, y_val, params: dict, label: str = "dnn") -> Trained:
    """Train a ReLU MLP with a Huber loss and log train and validation metrics per epoch."""
    import torch
    from torch import nn

    started = time.perf_counter()
    torch.manual_seed(SEED)
    torch.set_num_threads(max(1, min(4, os.cpu_count() or 1)))
    rng = np.random.default_rng(SEED)

    scaler = StandardScaler(with_mean=False)
    scaler.fit(x_train)
    xs_train = scaler.transform(x_train).astype(np.float32).tocsr()
    xs_val = scaler.transform(x_val).astype(np.float32).tocsr()
    ys_train = (np.asarray(y_train, dtype=np.float32) / DNN_TARGET_SCALE).astype(np.float32)
    ys_val = (np.asarray(y_val, dtype=np.float32) / DNN_TARGET_SCALE).astype(np.float32)

    layers: list = []
    width = xs_train.shape[1]
    for hidden in params["hidden"]:
        layers += [nn.Linear(width, hidden), nn.ReLU(), nn.Dropout(params["dropout"])]
        width = hidden
    layers.append(nn.Linear(width, 1))
    network = nn.Sequential(*layers)
    loss_fn = nn.HuberLoss(delta=DNN_HUBER_DELTA)
    optimizer = torch.optim.AdamW(
        network.parameters(), lr=params["lr"], weight_decay=params["weight_decay"]
    )
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer, factor=0.5, patience=3)

    def measure(features, targets) -> tuple[float, float]:
        predicted = _eval_in_chunks(network, features, torch)
        residual = predicted - targets
        absolute = np.abs(residual)
        huber = np.where(
            absolute <= DNN_HUBER_DELTA,
            0.5 * residual**2,
            DNN_HUBER_DELTA * (absolute - 0.5 * DNN_HUBER_DELTA),
        )
        return float(huber.mean()), float(absolute.mean() * DNN_TARGET_SCALE)

    history: list[dict] = []
    best_state, best_val_mae, best_epoch, stale = None, float("inf"), 0, 0
    row_count = xs_train.shape[0]
    for epoch in range(1, DNN_MAX_EPOCHS + 1):
        network.train()
        order = rng.permutation(row_count)
        for start in range(0, row_count, DNN_BATCH_SIZE):
            index = order[start : start + DNN_BATCH_SIZE]
            batch = torch.from_numpy(xs_train[index].toarray())
            target = torch.from_numpy(ys_train[index])
            optimizer.zero_grad()
            loss = loss_fn(network(batch).squeeze(1), target)
            loss.backward()
            optimizer.step()
        # Both sets are scored in eval mode (dropout off) so the curves are comparable.
        train_loss, train_mae = measure(xs_train, ys_train)
        val_loss, val_mae = measure(xs_val, ys_val)
        scheduler.step(val_loss)
        history.append(
            {
                "epoch": epoch,
                "train_loss": train_loss,
                "val_loss": val_loss,
                "train_mae_seconds": train_mae,
                "val_mae_seconds": val_mae,
                "lr": optimizer.param_groups[0]["lr"],
            }
        )
        logger.info(
            "%s epoch %2d/%d  loss train=%.4f val=%.4f | MAE train=%.1fs val=%.1fs | lr=%.2e",
            label, epoch, DNN_MAX_EPOCHS, train_loss, val_loss, train_mae, val_mae,
            optimizer.param_groups[0]["lr"],
        )
        if val_mae < best_val_mae - 1e-3:
            best_val_mae, best_epoch, stale = val_mae, epoch, 0
            best_state = {k: v.detach().clone() for k, v in network.state_dict().items()}
        else:
            stale += 1
            if stale >= DNN_PATIENCE:
                logger.info("%s early stop at epoch %d (best epoch %d)", label, epoch, best_epoch)
                break
    network.load_state_dict(best_state)
    linear = [module for module in network if isinstance(module, nn.Linear)]
    predictor = NumpyMLP(
        scaler,
        [module.weight.detach().numpy().T.astype(np.float32).copy() for module in linear],
        [module.bias.detach().numpy().astype(np.float32).copy() for module in linear],
        DNN_TARGET_SCALE,
    )
    parameter_count = int(sum(p.numel() for p in network.parameters()))
    return Trained(
        "dnn",
        predictor,
        {**params, "hidden": list(params["hidden"])},
        time.perf_counter() - started,
        history,
        {
            "best_epoch": best_epoch,
            "epochs_run": len(history),
            "parameters": parameter_count,
            "loss": f"Huber(delta={DNN_HUBER_DELTA * DNN_TARGET_SCALE:.0f} s)",
        },
    )
