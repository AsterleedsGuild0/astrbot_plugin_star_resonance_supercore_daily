import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

try:  # 优先使用真实的 AstrBot 安装
    import astrbot  # noqa: F401
except ImportError:
    sys.path.append(str(PLUGIN_ROOT / "tests" / "stubs"))
