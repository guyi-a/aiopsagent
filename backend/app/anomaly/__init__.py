"""异常检测算法模块。

跟 tools/anomaly.py 的关系:
- tools/anomaly.py  : @tool wrapper, agent 调用入口, JSON in/out
- anomaly/baseline.py: 算法核心 + baseline 数据访问层 (无 LangChain 依赖)

工具只负责把 dict 序列化, 算法换实现 (3σ → IsolationForest → LSTM-AE) 时
工具签名不变.
"""
