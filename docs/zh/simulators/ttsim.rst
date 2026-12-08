.. SPDX-License-Identifier: Apache-2.0

.. _sim-ttsim:

TTSim 与 Wormhole
==================

运行链路
--------

``ubuntu-wormhole`` 使用公共 QEMU 运行 Linux，独立设备 QEMU 加载
``libttsim.so``，通过 vfio-user 提供单芯片 Wormhole PCI 设备。
来宾安装官方 tt-kmd 驱动；模拟器共享库只在宿主加载。

模拟器配方位于 ``resources/simulators/ttsim/``。其主源码是项目固定的
QEMU 子模块，TTSim 与上游 PCI 模型的版本和 SHA-256 位于
``dependencies.toml``，该文件及适配补丁参与构建缓存身份。
设备侧 QEMU 使用独立源码副本；公共 QEMU 子模块不应用 TT 补丁。
构建包明确包含 ``libttsim.so``，并保留 QEMU 私有链接库的相对路径。
运行入口通过 ``COSIM_SIMULATOR_BINARY`` 定位库，无须源代码树或固定工作目录。
启动器同时检查启动日志和 vfio-user socket；启动日志本身不代表计算通过。

构建与验证
----------

在具备项目构建依赖的 Linux x86_64 宿主运行以下命令。
KVM 镜像构建与回归需要访问 ``/dev/kvm``；无权限时可用 sudo 执行相应命令。
每次回归使用新的输出目录。通用 CI 通过 ``ubuntu-wormhole`` 回归声明自动发现依赖。

.. code-block:: bash

   just build-all --machine resources/machines/ubuntu-wormhole.yaml --dry-run
   just build-simulator qemu 3
   just build-simulator ttsim 3
   just build-cosim
   just build-guest-image ubuntu/24.04/x86_64/tt-kmd/2.13.1-pre
   just test-regression build/wormhole-001 \
       build/images/ubuntu/24.04/x86_64/tt-kmd/2.13.1-pre ubuntu-wormhole

驱动栈镜像只安装固定内核、tt-kmd 与匹配 UAPI 头文件；设备配方负责加载驱动。
测试套件在来宾编译 ``brisc_add.c``，无需为测试修改重建镜像。
用例通过 ``/dev/tenstorrent/0`` 配置 TLB、向 tile (1,1) 写入 RV32 程序，
释放 BRISC 并检查普通加法、零和 32 位回绕的结果为 42、0、1。
只有完成标志与数值均正确才输出 ``TTSIM_COMPUTE_PASS`` 并返回 0；
通用 runner 还要求成功退出与会话清理。

边界与依赖
----------

本配方固定单芯片 Wormhole。保留上游 BAR 大小及 prefetchable 属性适配；
BAR2 使用模型固定的 1 MiB，BAR0/4 分别为 512 MiB/32 MiB。
没有验证 TT-Metalium、TTNN、Tensix 张量运算、多卡或 DMA 压力。
BRISC 整数测试不能证明完整浮点模型、性能或周期精度。

配方显式使用 ``--host-march=x86-64-v2`` 以运行在本次无 AVX2 的验收宿主。
上游默认是 x86-64-v3，且上游浮点契约要求硬件 FMA；因此这里的 v2 结果
仅用于 BRISC 整数链路，不应外推到完整浮点工作负载。
更换编译目标或固定依赖时使用新的输出目录并重新验收，避免混用产物。

设备 QEMU 与公共 QEMU 分开构建，以保持后端产物完整和公共源码干净，代价是
一次额外 QEMU 构建。待模型适配进入共同上游后，可进一步减少重复构建。
首次构建需要下载固定依赖；缓存也会重新校验摘要，损坏时明确失败。
