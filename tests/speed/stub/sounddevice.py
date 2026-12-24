"""假声卡：云端的机器没有麦克风和喇叭，真的那个库在 Linux 上一引用就报错。card.py 再换上会出声、会收音的那两个。"""


class PortAudioError(Exception):
    pass


def _none(*_a, **_k):
    raise PortAudioError("没有声卡")


InputStream = OutputStream = query_devices = check_input_settings = play = wait = _none


def _terminate():
    pass


_initialize = _terminate
