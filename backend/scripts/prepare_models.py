"""
Tải và chuẩn bị model nhận diện khuôn mặt học sâu (chỉ cần chạy khi muốn tạo lại / thay model;
thư mục ai/models đã có sẵn các file cần thiết).

    pip install onnx onnxruntime          # chỉ cần cho script này, không cần khi chạy server
    python scripts/prepare_models.py

Nguồn: InsightFace "buffalo_sc" (GitHub Releases) — gồm
  det_500m.onnx   : phát hiện mặt SCRFD (đầu vào động)  → được đóng băng về 640×640 thành det_500m_640.onnx
                    vì cv2.dnn của OpenCV 4.9 chưa đọc được ONNX có kích thước động
  w600k_mbf.onnx  : ArcFace MobileFaceNet (vector 512 chiều), dùng nguyên bản

Giấy phép: model InsightFace chỉ dùng cho mục đích nghiên cứu / phi thương mại. Nếu triển khai thương mại,
hãy thay bằng model có giấy phép phù hợp (cần chỉnh ai/deep.py cho đúng tiền xử lý của model đó).
"""
import io
import os
import sys
import urllib.request
import zipfile

URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_sc.zip"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ai", "models")


def main():
    os.makedirs(OUT, exist_ok=True)
    print("Đang tải", URL)
    data = urllib.request.urlopen(URL, timeout=120).read()
    z = zipfile.ZipFile(io.BytesIO(data))

    with open(os.path.join(OUT, "w600k_mbf.onnx"), "wb") as f:
        f.write(z.read("w600k_mbf.onnx"))
    print("✔ w600k_mbf.onnx")

    import onnx
    import onnxruntime as ort
    tmp_in = os.path.join(OUT, "_det_dynamic.onnx")
    tmp_static = os.path.join(OUT, "_det_static.onnx")
    with open(tmp_in, "wb") as f:
        f.write(z.read("det_500m.onnx"))
    try:
        m = onnx.load(tmp_in)
        for d, v in zip(m.graph.input[0].type.tensor_type.shape.dim, [1, 3, 640, 640]):
            d.ClearField("dim_param")
            d.dim_value = v
        del m.graph.value_info[:]
        for o in m.graph.output:
            for d in o.type.tensor_type.shape.dim:
                d.Clear()
        onnx.save(onnx.shape_inference.infer_shapes(m), tmp_static)
        # Để onnxruntime gộp hằng số (constant folding) và lưu lại đồ thị gọn, cv2.dnn đọc được
        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
        so.optimized_model_filepath = os.path.join(OUT, "det_500m_640.onnx")
        ort.InferenceSession(tmp_static, so, providers=["CPUExecutionProvider"])
        print("✔ det_500m_640.onnx")
    finally:
        for p in (tmp_in, tmp_static):
            if os.path.exists(p):
                os.remove(p)
    print("Xong. Model nằm trong", os.path.abspath(OUT))


if __name__ == "__main__":
    sys.exit(main())
