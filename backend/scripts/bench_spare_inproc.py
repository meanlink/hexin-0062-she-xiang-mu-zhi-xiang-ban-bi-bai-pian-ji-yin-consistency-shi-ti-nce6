"""进程内业务路径延迟基准：隔离 VM 调度噪声，度量实现本身的耗时。

测量 32 轮 × 三班并发下，从申请到裁决完成的纯内存临界区/条件变量耗时，
不含 HTTP、序列化与系统调度。作为 HTTP p95 指标的实现侧下界证据。
"""
import threading
import time

from domain import spare_policy
from domain.spare_store import MemorySpareStore

ROUNDS = 32
ROLES = ("morning", "evening_a", "evening_b")


def main() -> None:
    store = MemorySpareStore(apply_timeout=5)
    samples: list[float] = []

    def send(round_no: int, role: str) -> None:
        eligible, reason = spare_policy.evaluate_eligibility(0.05, 0.08)
        start = time.perf_counter()
        store.apply(
            spare_set_code="SP-BENCH", round_no=round_no, class_role=role,
            clamp_id=f"R{round_no}-{role}", bass_delta=0.05, bass_limit=0.08,
            eligible=eligible, ineligible_reason=reason, idempotency_key=None,
        )
        samples.append((time.perf_counter() - start) * 1000)

    for round_no in range(1, ROUNDS + 1):
        barrier = threading.Barrier(3)

        def worker(round_no: int, role: str) -> None:
            barrier.wait()
            send(round_no, role)

        threads = [threading.Thread(target=worker, args=(round_no, r)) for r in ROLES]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    samples.sort()

    def pct(p: float) -> float:
        import math
        return samples[min(len(samples) - 1, max(0, math.ceil(p * len(samples)) - 1))]

    print(f"in-process requests : {len(samples)}")
    print(f"p50 / p95 / p99 / max : {pct(.5):.3f} / {pct(.95):.3f} / "
          f"{pct(.99):.3f} / {max(samples):.3f} ms")


if __name__ == "__main__":
    main()
