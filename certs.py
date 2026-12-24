"""Windows 上核对网站证书，交给 Windows 自己做。

新装的 Windows 只带很少几张根证书，别的等用到时它自己去取。Python 自带的核对办法不会叫它去取，只会说“证书不对”：
模型下不下来、密钥接不上、更新也查不了，可浏览器样样正常。公司自己装的证书也一样照认。核对本身一点没放松。"""
from __future__ import annotations

import sys


def use_system() -> bool:
    """每个要上网的进程开头叫一次。没装 truststore（从源码跑、旧环境）就照原来的办法。"""
    if sys.platform != "win32":
        return False
    try:
        import truststore
        truststore.inject_into_ssl()
        return True
    except Exception as e:  # noqa: BLE001 换不成也能用，只是新装的系统上可能连不上
        print(f"没能用上系统的证书核对：{e!r}", flush=True)
        return False
