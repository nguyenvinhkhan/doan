"""
Đo độ chính xác nhận diện (so sánh bộ LBP cũ và bộ học sâu mới) trên tập ảnh có nhãn.

    python scripts/benchmark_accuracy.py <thư_mục_ảnh> <file_cặp.csv>

File CSV có 3 cột: file_x,file_y,Decision  (Decision = Yes nếu 2 ảnh cùng 1 người, No nếu khác người)
Ví dụ tập mẫu: https://github.com/serengil/deepface/tree/master/tests/unit/dataset (master.csv)

Nên đo trên ảnh chụp thật tại nơi đặt máy chấm công (nhiều ảnh mỗi nhân viên, nhiều điều kiện sáng) để chọn
ngưỡng face_match_threshold phù hợp: ngưỡng nên nằm giữa "khác người: lớn nhất" và "cùng người: nhỏ nhất".
"""
import base64
import csv
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from ai import deep, detector   # noqa: E402


def b64(path):
    return "data:image/jpeg;base64," + base64.b64encode(cv2.imencode(".jpg", cv2.imread(path))[1]).decode()


def evaluate(name, vecs, rows):
    s, y = [], []
    for r in rows:
        if r["file_x"] in vecs and r["file_y"] in vecs:
            s.append(float(vecs[r["file_x"]] @ vecs[r["file_y"]]))
            y.append(r["Decision"].strip().lower() == "yes")
    s, y = np.array(s), np.array(y)
    pos, neg = s[y], s[~y]
    if not len(pos) or not len(neg):
        print(f"{name}: không đủ cặp để đánh giá"); return
    auc = np.mean([(p > n) + 0.5 * (p == n) for p in pos for n in neg])
    best = max((np.mean((s >= t) == y), t) for t in np.unique(s))
    print(f"\n── {name}: {len(pos)} cặp cùng người, {len(neg)} cặp khác người")
    print(f"   AUC = {auc:.4f} | độ chính xác tốt nhất = {best[0]*100:.1f}% (ngưỡng {best[1]:.3f})")
    print(f"   cùng người : nhỏ nhất {pos.min():.3f} | trung vị {np.median(pos):.3f}")
    print(f"   khác người : lớn nhất {neg.max():.3f} | p99 {np.percentile(neg, 99):.3f} | trung vị {np.median(neg):.3f}")
    print(f"   nhận đúng cùng-người khi KHÔNG nhầm ai: {np.mean(pos > neg.max())*100:.1f}%")


def main():
    if len(sys.argv) != 3:
        print(__doc__); return 1
    folder, csv_path = sys.argv[1], sys.argv[2]
    rows = list(csv.DictReader(open(csv_path, encoding="utf-8-sig")))
    files = sorted({r["file_x"] for r in rows} | {r["file_y"] for r in rows})
    lbp, dp = {}, {}
    for f in files:
        path = os.path.join(folder, f)
        e = detector.get_face_encoding(b64(path))
        if e is not None:
            lbp[f] = np.array(e, np.float32)
        if deep.available():
            r = deep.analyze(cv2.imread(path), check_quality=False)
            if r["ok"]:
                dp[f] = r["embedding"]
    print(f"{len(files)} ảnh | phát hiện được mặt: LBP {len(lbp)}, học sâu {len(dp)}")
    evaluate("LBP + Haar (bản cũ)", lbp, rows)
    if deep.available():
        evaluate("ArcFace + SCRFD (bản mới)", dp, rows)
    else:
        print("\nModel học sâu chưa sẵn sàng:", deep.load_error())
    return 0


if __name__ == "__main__":
    sys.exit(main())
