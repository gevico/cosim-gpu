.. SPDX-License-Identifier: Apache-2.0

.. _contrib-add-simulator:

新增模拟器
==========

当需要接入新的设备模拟器（例如新的 GPU 架构模型、功能仿真器或独立设备进程）时，
按照本指南完成声明与接入。公共构建器、Rust 启动器与 CI 选择器均通过配方自动发现
后端，无需在公共代码中硬编码模拟器或设备名称。

架构边界
--------

仓库将以下五层职责拆分到独立目录，各自按接口组合：

- **模拟器配方**\ （``resources/simulators/<name>/``）：源码位置、构建方式、编译产物、
  可选运行入口与停机方式。
- **设备配方**\ （``resources/devices/<category>/<device>/``）：硬件 PCI 身份、计算 ISA、
  运行时客户机初始化资产，以及每个模拟器的模型文件与启动模板。
- **vHost 模板**\ （``resources/vhosts/``）：客户机架构、机器类型与连接方式。
- **OS 镜像配方**\ （``resources/images/recipes/``）：无设备绑定的操作系统与软件栈镜像。
- **工作负载与回归**\ （``tests/recipes/``、``tests/regressions/``）：测试程序与回归场景。

同一个模拟器可以支撑多个设备，同一个设备也可以有多个模拟器实现；修改设备模型或
初始化脚本不会使模拟器的编译缓存失效。

1. 声明模拟器配方
-----------------

在 ``resources/simulators/<name>/`` 下创建模拟器目录（标识为 1 到 48 个 ASCII
字母、数字、下划线或连字符），至少包含 ``recipe.toml`` 与 ``build.py``：

.. code-block:: toml

   # resources/simulators/<name>/recipe.toml
   schema = 1

   [source]
   path = "third_party/<name>"

   [build]
   entry = "build.py"
   config = "Release"
   binary = "<simulator-binary>"
   files = []
   arguments = []
   inputs = []

   [runtime]
   entry = "run.py"          # 可选：原生二进制可直接接受模型文件时省略
   binary = "python3"        # 可选：默认直接执行 build.binary；解释器入口可指定 python3
   needs_source = false      # 可选：运行期若需加载源码树中的配置模块则设为 true
   shutdown = "lifeline"     # 可选：lifeline（默认）或 poweroff（需客户机正常关机落盘）

``build.py`` 导出统一入口 ``build(recipe, output, jobs, arguments, targets)``：

.. code-block:: python

   def build(recipe, output, jobs, arguments, targets):
       """将 recipe.source 编译并把产物写入 output 目录。"""

- **外部源码统一通过 ``third_party/`` 引入**：新模拟器的外部上游源码统一作为 git submodule
  添加到 ``third_party/<name>``\ （并在 ``[source]`` 中声明 ``path = "third_party/<name>"``，
  同步登记到 ``MAINTAINERS.yml``），不要在 ``build.py`` 中临时下载源码压缩包（tarball）或
  单文件再现场打补丁。这样 ``resources/execution.py`` 可以按需初始化子模块，构建缓存与回归
  溯源（``provenance.json``）可直接复用 gitlink commit 身份并支持离线复现。
- 产物必须写入 ``output``\ （默认 ``build/<name>/<host_arch>/<config>/``），并包含
  ``recipe.binary`` 以及 ``build.files`` 声明的附加文件或目录（目录名以 ``/`` 结尾）。
  目标 ELF 二进制在 ``output`` 目录内通过 ``DT_NEEDED`` / ``DT_RUNPATH`` 引用的私有
  共享库（如 QEMU 的 ``libvfio-user.so.0``）会在打包阶段自动发现并随运行产物一同打包，
  无需在 ``recipe.toml`` 中硬编码构建系统内部路径。
- 若运行时需要前置组装参数或模型配置，在同目录提供 ``run.py`` 并在 ``[runtime]``
  中声明 ``entry = "run.py"``；启动器会注入环境变量 ``COSIM_SIMULATOR_BINARY`` 指向
  编译后的主二进制。

完整字段规范见 :ref:`ref-simulator-device-recipes`。

2. 接入设备配方与运行时初始化
-----------------------------

在 ``resources/devices/<category>/<device>/`` 下维护设备身份与后端实现：

1. **硬件与客户机契约**\ （``device.toml``，``schema = 1``）：

   .. code-block:: toml

      schema = 1

      [pci]
      vendor_id = 0x1002
      device_id = 0x74a1
      rom = "third_party/..."          # 可选

      [compute]
      isa = "gfx942"                   # 可选：供工作负载编译与检验读取
      hipflags = "--offload-arch=gfx942 -O2"

      [guest]
      initialize = "initialize.sh"     # 可选：运行时挂载到客户机执行的设备初始化脚本
      unset = []                       # 可选：该设备需要取消的客户机环境变量

      [guest.files]
      # 相对设备目录或工作区根路径的固件/配置，运行回归时通过 9p 注入 $COSIM_DEVICE_DIR

   不要把设备固件、discovery 表或设备专用 systemd 服务写进 OS 镜像；设备初始化应通过
   ``[guest]`` 与 ``initialize.sh`` 在运行时注入，保持 OS 镜像与设备解耦。

2. **模拟器后端声明**\ （``<simulator>.yaml``，``version: 1``）：

   .. code-block:: yaml

      version: 1
      recipe:
        simulator: <name>
        kind: <device>-<name>
        model: <model-file>
        ready_log: "vfio-user server listening"
        runtime:
          command: |
            [
              "{{ entry }}",
              "--socket", "{{ socket }}",
              "--model", "{{ model_file }}"
            ]
        defaults:
          memory_regions:
            - {name: vram, size: 16G, align: 2M}
        requirements:
          memory_map: true
          regions:
            vram: {power_of_two: true}
        parameters: {}
        checks:
          sources: []
          commands: []

   - ``runtime.command`` 使用 MiniJinja 渲染字符串数组，可用变量见
     :ref:`ref-device-adapters`。
   - 可选的 ``checks`` 用于声明该设备实现的独立离线自检；共用同一模拟器的其他设备
     不会继承这些检查。

3. 组合机器拓扑与回归
---------------------

1. 在 ``resources/machines/<machine>.yaml`` 中导入设备 YAML 与 vHost 模板，组合成
   完整机器：

   .. code-block:: yaml

      version: 1
      imports:
        - vhosts/qemu.yaml
        - devices/<category>/<device>/<simulator>.yaml
      machines:
        - id: m0
          vhost:
            use: vhost-x86
            image: ubuntu/24.04/x86_64/rocm/7.0
            root_bus: virtio
            cmdline: "console=ttyS0 root=/dev/vda1 rw nokaslr modprobe.blacklist=amdgpu"
          devices:
            - {use: <device-template>}

2. 如需纳入 CI 回归，在 ``tests/regressions/<name>.toml`` 添加最小回归声明（CI 缩容
   或覆盖配置放在 ``tests/regressions/overlays/``，通过 ``overlays = [...]`` 叠加）：

   .. code-block:: toml

      machine = "resources/machines/<machine>.yaml"
      suite = "hip"

   公共 CI 测试会自动从配方目录发现模拟器、设备、镜像与回归声明，并按设备元数据校验可选的
   ``[compute]`` 与 ``[guest]`` 字段；接入新后端时无需修改公共测试中的中央名单。

3. 将新增目录和文件归属到 ``MAINTAINERS.yml`` 中对应或新增的 area。

4. 验证与提交流程
-----------------

先运行不依赖大镜像构建的静态与配方检查：

.. code-block:: bash

   just build-simulator <name>
   just export json resources/machines/<machine>.yaml
   just check-topology resources/machines/<machine>.yaml
   just build-all --machine resources/machines/<machine>.yaml --dry-run
   just check-rust
   just test-python
   just check-maintainers
   just docs-check

确认 ``export json`` 解析出的命令、环境变量、设备 ``[compute]``/``[guest]`` 元数据与
``build-all --dry-run`` 推导出的构建步骤均符合预期后，再使用真实镜像运行端到端验证：

.. code-block:: bash

   just build-guest-image <image-recipe>
   just run-topology resources/machines/<machine>.yaml

相关页面
--------

- 模拟器与设备配方字段参考：:ref:`ref-simulator-device-recipes`
- 新增 vHost 与镜像配方：:doc:`add_vhost_recipe`
- 设备适配器与模板变量：:ref:`ref-device-adapters`
- CI 验证与选择机制：:doc:`ci`
- 维护者归属与检查：:doc:`maintainers`
