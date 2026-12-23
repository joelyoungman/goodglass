# Third-party models, tools and libraries

GoodGlass's own licence is in `LICENSE.md` (`LICENSE.txt` in an installed copy). These parts keep their own.

**Shipped in the installers, unchanged:** the three face models (in `models/`) and, on Windows, uv. Their licence texts are in
`licenses/`.

**Downloaded by your computer from the people who publish them:** uv (on a Mac), Python, the libraries (from PyPI, and
download.pytorch.org on Windows), ffmpeg, and the image model on first use. ffmpeg is a separate program that GoodGlass
runs; GoodGlass doesn't contain or distribute it.

| What | Used for | Licence | Source |
|---|---|---|---|
| SigLIP 2 so400m (`google/siglip2-so400m-patch14-384`) | search by description, look-alikes | Apache-2.0 | [Hugging Face](https://huggingface.co/google/siglip2-so400m-patch14-384) (downloaded, not shipped) |
| YuNet face detector (`face_detection_yunet_2023mar.onnx`) | finding faces | MIT | [opencv/opencv_zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) |
| SFace face recognizer (`face_recognition_sface_2021dec.onnx`) | telling people apart | Apache-2.0 | [opencv/opencv_zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) |
| MediaPipe Face Landmarker (`face_landmarker.task`) | eyes open/closed and smiles | Apache-2.0 | [Google AI Edge](https://ai.google.dev/edge/mediapipe/solutions/vision/face_landmarker) |
| MediaPipe Object Detector, EfficientDet-Lite2 (`efficientdet_lite2.tflite`) | what a photo is of, for where the subject sits | Apache-2.0 | [Google AI Edge](https://ai.google.dev/edge/mediapipe/solutions/vision/object_detector) |
| Manrope typeface (`fonts/Manrope.ttf`) | the app's lettering | SIL Open Font License 1.1 (`licenses/Manrope-OFL.txt`) | [googlefonts/manrope](https://github.com/googlefonts/manrope) |
| ffmpeg, ffprobe | video frames, lengths, playable copies | GPL-3.0 (builds with libx264) | Windows: [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) via [GyanD/codexffmpeg](https://github.com/GyanD/codexffmpeg); Mac: [martin-riedl.de](https://ffmpeg.martin-riedl.de). Source: [ffmpeg.org](https://ffmpeg.org/download.html) |
| PyTorch, Transformers | runs SigLIP | BSD-3, Apache-2.0 | |
| MediaPipe, OpenCV | runs the face models | Apache-2.0 | |
| rawpy / LibRaw | RAW files | MIT / LGPL-2.1 or CDDL-1.0 | |
| Pillow, pillow-heif | JPEG, HEIC | MIT-CMU, BSD-3 (libheif LGPL-3.0) | |
| scikit-learn, NumPy, ImageHash, ExifRead | face groups, maths, look-alikes, EXIF | BSD-3, BSD-2 | |
| Starlette, Uvicorn, MCP SDK | the local web page, the MCP server | BSD-3, MIT | |
| Send2Trash | the Recycle Bin / Trash | BSD-3 | |
| SciPy, matplotlib, sentencepiece, protobuf, pydantic, cryptography, truststore | used by the libraries above | BSD-3, matplotlib licence, Apache-2.0, MIT | |
| huggingface_hub, certifi, tqdm | downloads | Apache-2.0, MPL-2.0, MPL-2.0 and MIT | |
| NVIDIA CUDA libraries (inside PyTorch's CUDA build) | indexing on an NVIDIA card | NVIDIA's CUDA licence | |
| uv (installer only) | installs Python and the libraries | MIT / Apache-2.0 | [astral-sh/uv](https://github.com/astral-sh/uv) |

The culling view and the Mac installer grew out of [Photo Cull](https://github.com/joelyoungman/photo-cull), also by Joel Young.
