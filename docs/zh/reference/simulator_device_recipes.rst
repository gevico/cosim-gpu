.. SPDX-License-Identifier: Apache-2.0

.. _ref-simulator-device-recipes:

模拟器与设备配方
================

机器组合 vHost 与设备实例。同一个模拟器可以实现多个设备，同一个设备也可以有多个模拟器实现。
选择模拟器本身不决定设备型号或客户机镜像。

目录与职责
----------

.. list-table::
   :header-rows: 1

   * - 资源
     - 职责
   * - ``resources/vhosts/``
     - 客户机机器与连接协议、可执行目标和引导配置。
   * - ``resources/simulators/<name>/``
     - 源码、构建实现、运行入口和模型输入接口。
   * - ``resources/devices/<category>/<device>/``
     - 身份、模型数据、固件、设备初始化与参数约束。
   * - ``resources/images/recipes/``
     - 操作系统、内核、软件包、provisioning 输入与镜像导出文件。
   * - ``tests/recipes/``
     - 工作负载、客户机测试执行与结果要求。

vHost 和 QEMU 设备模型共享 QEMU 模拟器构建。MI300X、MI455X 属于设备资源，公共 builder
不识别这些型号。机器显式选择设备实现和镜像；客户机驱动必须能够驱动所选设备。

模拟器配方
----------

``resources/simulators/<name>/recipe.toml`` 使用 ``schema = 1``。模拟器标识由
1 到 48 个 ASCII 字母、数字、下划线或连字符组成，公共代码不维护后端名称名单。

.. list-table::
   :header-rows: 1

   * - 字段
     - 含义
   * - ``source.path``
     - 相对工作区的源码目录，由子模块 gitlink 或仓库内源码树标识版本。
   * - ``build.entry``
     - 当前模拟器目录中的 Python 构建实现。
   * - ``build.config`` / ``build.binary``
     - 后端解释的构建配置与主产物文件名，文件名可使用 ``{host_arch}``。
   * - ``build.output``
     - 可选的 ``build/`` 下输出目录，默认是 ``build/<name>/<host_arch>/<config>/``。
   * - ``build.arguments`` / ``build.inputs`` / ``build.files``
     - 默认编译参数、当前模拟器目录中的额外构建输入，以及额外产物文件或目录（以 ``/`` 结尾）。
   * - ``runtime.entry``
     - 当前模拟器目录中的可选运行入口；原生程序可以直接接收模型文件。
   * - ``runtime.binary`` / ``runtime.needs_source`` / ``runtime.shutdown``
     - 可选的运行解释器（如 ``python3``）、运行期是否需要源码树，以及停机模式（``lifeline`` 或 ``poweroff``）。

构建
~~~~

公共 builder 加载 ``build.entry`` 并调用
``build(recipe, output, jobs, arguments, targets)``，由后端选择构建系统并解释输出目标。
gem5 使用 SCons，rocjitsu 使用 CMake，QEMU 在一次构建中配置所有需要的客户机可执行目标。
设备模型文件是运行输入，不进入模拟器编译缓存键。

.. code-block:: bash

   just build-simulator gem5 1
   just build-simulator rocjitsu
   just build-simulator qemu 4 --target=qemu-system-riscv64
   just run-simulator-recipe rocjitsu

构建统一经过 ``scripts/host/dev.sh``，由 ``COSIM_ENV=host`` 或 ``COSIM_ENV=container``
选择环境。``build-gem5``、``build-rocjitsu``、``build-qemu`` 是使用同一套配方实现的命令快捷入口。
``GEM5_BUILD_DIR`` 保留给旧 gem5 快捷入口；通用构建命令可用 ``--output`` 指定输出。

启动
~~~~

设备配方的 ``runtime.command`` 渲染参数数组。``config`` 是设备 YAML，``entry`` 是可选的模拟器入口，
``model_file`` 是所选设备模型文件。原生后端可以直接使用 ``model_file``，无需增加 wrapper。
``runtime.binary`` 指定实际执行的程序，也可以是入口所需的解释器。

启动器从构建配方推导 ``COSIM_SIMULATOR_BINARY``，解释器入口据此找到编译后的实现。
gem5 使用自己的可执行程序执行入口，由入口负责实例化与事件循环；rocjitsu 的 Python 入口
将模型 JSON 与 PCI 身份组合后执行编译好的模拟器。

模型输入
~~~~~~~~

设备配方的 ``model`` 选择设备目录中的实际文件，由模拟器解释。
gem5 模型模块导出 ``add_arguments(parser, recipe)`` 与 ``build(args)``。
rocjitsu 使用 JSON；运行入口读取设备目录的完整 YAML 模型并生成 JSON，PCI ID 由 ``device.toml`` 唯一拥有。
运行入口将组合后的 JSON 写入会话设备目录，保留实际运行配置与日志。

设备配方
--------

``device.toml`` 使用 ``schema = 1``，其中 ``[pci]`` 拥有共享身份与 ROM 路径，
可选 ``[compute]`` 声明目标 ISA 与编译标志（``isa``、``hipflags``），
可选 ``[guest]`` 声明运行时注入客户机的初始化脚本（``initialize``）、固件/配置文件（``files``）
与需取消的环境变量（``unset``）。实现 YAML 使用拓扑 ``version: 1``，包含 ``recipe`` 映射：

.. list-table::
   :header-rows: 1

   * - 字段
     - 含义
   * - ``simulator``
     - 引用模拟器构建与运行配方。
   * - ``kind`` / ``runtime.command`` / ``ready_log``
     - 启动参数与就绪协议。
   * - ``model``
     - 当前设备目录中的模型输入文件名。
   * - ``defaults``
     - 实例默认值，包括内存区域与客户机提示。
   * - ``parameters`` / ``requirements``
     - 允许覆盖的参数，以及内存映射、区域等约束。

可选的 ``checks`` 映射属于具体设备实现。``checks.commands`` 声明原生命令参数数组，
``checks.sources`` 声明所需源码或文件。CI 在所选开发环境中按设备实现与配置去重执行，
``COSIM_DEVICE_CONTEXT`` 提供解析后的设备 JSON。
两个设备共用模拟器时，不会继承彼此的模型检查，实例覆盖也不能删除这些检查。

组合顺序为身份、实现默认值、机器实例覆盖。实例不能替换身份或配方选择的入口和模型文件。
路径拒绝父目录跳转与逃逸符号链接。不同设备可以引用相同模拟器，同时保留各自的模型与身份。
每个实例仍启动独立进程，构建依赖则去重。

选择与构建
----------

Rust 解析器展开导入与模板，``inspect`` 将同一份结果提供给构建和 CI planner，
不检查产物、不启动进程：

.. code-block:: bash

   just run-cli inspect resources/machines/ubuntu-mi455x.yaml
   just build-all --machine resources/machines/ubuntu-mi455x.yaml --dry-run
   just build-all --machine resources/machines/ubuntu-mi455x.yaml

在终端直接运行 ``build-all``，会先从模拟器配方发现后端选项，再选择匹配的机器。
非交互环境显式传入 ``--machine``；重复该参数可合并多个机器的依赖。
预览包含从引导文件、磁盘、设备 ROM/模型引用以及模拟器/镜像声明推导的源码模块，
没有镜像的机器也会包含其设备依赖。
也可用后端名约束选择，例如
``just build-all gem5 rocjitsu --machine <first> --machine <second>``。
planner 初始化所选源码模块，按所需产物的并集为每个模拟器构建一次，然后构建所选镜像。
工作负载编译由测试配方负责，与系统构建分开。

使用 rocjitsu
-------------

``resources/machines/ubuntu-mi455x.yaml`` 将 rocjitsu 实现的 MI455X 与
``ubuntu/24.04/x86_64/rocm/10.3`` 客户机镜像组合。这是机器配置中的选择，
不构成后端到镜像的固定映射。MI455X 的 discovery 表、初始化脚本与 IMU 生成器由
``resources/devices/gpu/mi455x/device.toml`` 的 ``[guest]`` 声明并在运行期注入，
OS 镜像本身保持设备无关。

.. code-block:: bash

   just build-all --machine resources/machines/ubuntu-mi455x.yaml
   just run-topology resources/machines/ubuntu-mi455x.yaml
   just test-regression build/mi455x-regression \
       build/images/ubuntu/24.04/x86_64/rocm/10.3 \
       ubuntu-mi455x

源码来自固定版本的 ``third_party/rocm-systems`` 子模块，构建使用其中的
``emulation/rocjitsu``，可执行程序输出到 ``build/rocjitsu/<host_arch>/Release/``。
MI455X 模型 YAML 保存在设备资源目录，上游 MIT 声明保留在 ``docs/NOTICE.md``；运行时不从构建树复制 profile。
CMake 与工具链要求属于模拟器构建实现，共享开发镜像提供这些依赖。

相关页面
--------

- vHost 镜像：:doc:`vhost_image_recipe`
- 启动协议：:doc:`device_adapters`
- 拓扑字段：:doc:`topology_schema`
- CI 与测试配方：:ref:`contrib-ci`
