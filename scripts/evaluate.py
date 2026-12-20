"""Fase 1 — Relatório de avaliação de acurácia e gráficos FAR×FRR em DATA_DIR/review/ (§7A.7)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import get_settings  # noqa: E402
from app.db.session import get_engine, run_migrations  # noqa: E402
from app.evaluation.evaluator import EvaluationService  # noqa: E402
from app.sources.sync import recalculate_night_embeddings  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Avaliação de acurácia (seção 7A.7).")
    parser.add_argument(
        "--comparar-clahe",
        action="store_true",
        help="Compara acurácia noturna com e sem CLAHE.",
    )
    return parser.parse_args()


def _save_far_frr_plot(curve: list[dict], out_path: Path, title: str, thr_used: float, thr_sug: float | None) -> None:
    if not curve:
        return
    thrs = [pt["limiar"] for pt in curve]
    frrs = [pt["frr"] * 100.0 for pt in curve]
    fars = [pt["far"] * 100.0 if pt["far"] is not None else None for pt in curve]

    plt.figure(figsize=(8, 4.5))
    plt.plot(thrs, frrs, label="FRR (%) - Falsa Rejeição", color="#0d6efd", linewidth=2)
    if any(f is not None for f in fars):
        plt.plot(thrs, [f or 0.0 for f in fars], label="FAR (%) - Falsa Aceitação", color="#dc3545", linewidth=2)
    plt.axvline(thr_used, color="#6c757d", linestyle="--", label=f"Atual ({thr_used:.2f})")
    if thr_sug is not None:
        plt.axvline(thr_sug, color="#198754", linestyle="-.", label=f"Sugerido ({thr_sug:.2f})")
    plt.title(title)
    plt.xlabel("Limiar de similaridade")
    plt.ylabel("Taxa (%)")
    plt.grid(True, alpha=0.3)
    plt.legend()
    plt.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(out_path, dpi=120)
    plt.close()


def _print_eval(ev) -> None:
    det = json.loads(ev.detalhes)
    sim_label = " [SIMULADA]" if ev.simulada else ""
    print(f"\n=== Modo: {ev.modo.upper()}{sim_label} (status={ev.status}) ===")
    print(
        f"Pessoas={ev.n_pessoas} | Genuínos={ev.n_genuinos} | Impostores={ev.n_consultas_impostor} | "
        f"Limiar atual={ev.limiar_usado:.2f} | Sugerido={ev.limiar_sugerido if ev.limiar_sugerido is not None else '—'}"
    )
    if ev.status == "ok":
        print(
            f"Acurácia={ev.acuracia*100:.2f}% | FRR={ev.frr*100:.2f}% | "
            f"Erro ID={ev.erro_identidade*100:.2f}% | "
            f"FAR={(f'{ev.far*100:.2f}%' if ev.far is not None else '—')} | "
            f"EER={(f'{ev.eer*100:.2f}%' if ev.eer is not None else '—')}"
        )
        for p in det.get("por_pessoa", []):
            print(
                f"  - {p['nome']}: rostos={p['rostos_testados']}, "
                f"acurácia={p['acuracia']*100:.1f}%, FRR={p['frr']*100:.1f}%"
            )
    else:
        print(f"Motivo: {det.get('motivo')}")


def main() -> int:
    args = parse_args()
    settings = get_settings()
    settings.ensure_data_dirs()
    run_migrations(settings)
    engine = get_engine(settings)
    service = EvaluationService(settings=settings, engine=engine)

    if args.comparar_clahe:
        orig_clahe = settings.night_clahe
        for flag in (True, False):
            settings.night_clahe = flag
            recalculate_night_embeddings(settings, engine)
            results = service.run_evaluation(disparo="manual")
            night = next(r for r in results if r.modo == "noite")
            print(f"\n--- Comparação CLAHE={flag} ---")
            _print_eval(night)
        settings.night_clahe = orig_clahe
        return 0

    results = service.run_evaluation(disparo="manual")
    for ev in results:
        _print_eval(ev)
        det = json.loads(ev.detalhes)
        _save_far_frr_plot(
            curve=det.get("curva", []),
            out_path=settings.review_dir / f"far_frr_{ev.modo}.png",
            title=f"Curva FAR x FRR ({ev.modo})",
            thr_used=ev.limiar_usado,
            thr_sug=ev.limiar_sugerido,
        )
    print(f"\nGráficos salvos em: {settings.review_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
