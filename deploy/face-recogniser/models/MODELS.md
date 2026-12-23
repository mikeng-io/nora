# Models

Both come from [OpenCV Zoo](https://github.com/opencv/opencv_zoo) at commit
`48b10fa505aeb51fbd127fc60a5c660040e823b7`. They are fetched when the image is built, with
upstream's licence file for each, and every file is kept only if its sha256 matches the pin in
`facerec/models.py`; none is committed. In the image the licences sit beside the models in
`/app/models/`.

| file | does | sha256 | licence |
|---|---|---|---|
| `face_detection_yunet_2023mar.onnx` | YuNet: finds faces and five landmarks | `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` | MIT, [upstream](https://github.com/opencv/opencv_zoo/blob/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_detection_yunet/LICENSE), `LICENSE-yunet` |
| `face_recognition_sface_2021dec.onnx` | SFace: a 128-number vector for an aligned face | `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79` | Apache 2.0, [upstream](https://github.com/opencv/opencv_zoo/blob/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_recognition_sface/LICENSE), `LICENSE-sface` |

These are the exact files the trial that chose the models used. A different file is a different
matcher: change the pin, and its vectors carry a different fingerprint.
