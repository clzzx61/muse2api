"""账号池与对外接口：把注册成功的账号变成可供其他项目调用的服务。

  session.py    续期与唤醒
  keepalive.py  后台定时续期
  pool.py       账号池调度（租用、归还、冷却、失效）
  drivers/      对接层（接口定义、直连实现、离线模拟实现）
  jobs.py       任务队列
  keys.py       API 密钥
  routes_v1.py  OpenAI 兼容的对外接口
  routes_admin.py 账号池管理接口
"""
