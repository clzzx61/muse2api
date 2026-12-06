# 第三方组件与许可声明

本项目的 Muse 直连通道（`musepy/gateway/`）与任务流程（`museapi/drivers/gateway_driver.py`）
移植自开源项目 **Muse4AI**，账号续期的处理思路参考了开源项目 **muse2api**（czg86389-hub）。
以下保留它们各自的许可声明。

---

## Muse4AI

来源：Muse4AI 桌面应用（作者 Andrew Babo，网站 https://muse4ai.andrewbabo.com ）。
移植时所依据的本地副本位于 `Muse4AI/desktop/src/shared/gateway/` 与 `Muse4AI/desktop/src/main/`。

涉及文件：`musepy/gateway/proto.py`、`noise.py`、`client.py`、`events.py`、`signals.py`、
`museapi/drivers/gateway_driver.py`、`museapi/prompt.py` 中的提示词模板。

```
MIT License

Copyright (c) 2026 Andrew Babo

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## muse2api

来源：https://github.com/czg86389-hub/muse2api

参考内容：会话续期与 Cookie 轮换的处理思路（`museapi/session.py`）。

```
MIT License

Copyright (c) 2026 MUSE2API Authors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
