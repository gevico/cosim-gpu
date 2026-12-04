.. SPDX-License-Identifier: Apache-2.0

.. _launcher-rust-workspace:

Rust 工作区
============

本页说明启动器的 crate 划分、模块职责、公开接口和扩展点，供修改启动器或接入新设备模型时参考。

工作区结构
-----------

工作区包含 ``cosim-topology``\ 、``cosim-runtime``\ 和 ``cosim-cli``\ 三个 crate。``cosim-cli``\ 依赖另外两个 crate，``cosim-runtime``\ 依赖 ``cosim-topology``\ ，依赖方向决定了“文档解析不接触主机，执行逻辑才接触主机”的分层。

.. mermaid::

   flowchart TD
       C[cosim-cli] --> T[cosim-topology]
       C --> R[cosim-runtime]
       R --> T

模块职责
---------

.. list-table::
   :header-rows: 1

   * - 路径
     - 职责
   * - ``crates/cosim-cli/src/main.rs``
     - Clap 子命令、信号升级、标准输入生命线、事件输出和 verdict 行。
   * - ``crates/cosim-topology/src/raw.rs``\ 、``model.rs``\ 、``size.rs``
     - 解码后的输入类型、校验后的类型（``Topology``\ 、``Machine``\ 、``Vhost``\ 、``Device``\ 、``Disk``\ ）和 ``ByteSize``\ 。
   * - ``crates/cosim-topology/src/loader.rs``\ 、``resolve.rs``\ 、``recipe.rs``
     - 导入、``--overlay`` 分层合并、模板继承、设备/模拟器/镜像配方解析、数量展开和校验。
   * - ``crates/cosim-topology/src/adapter/``
     - 统一的 ``TemplateDevice`` 模板适配器（支持可选 ``ready_log`` 与 ``qmp`` 探针）、vHost 参数渲染和 ``Probe``\ 。
   * - ``crates/cosim-topology/src/layout.rs``
     - 给定 ``PageSize``\ 时计算内存池和客户机物理地址区间。
   * - ``crates/cosim-runtime/src/env.rs``\ 、``images.rs``\ 、``layout.rs``\ 、``plan.rs``
     - ``ExecEnv``\ 、纯 Rust 镜像产物检查（``manifest.json`` 与溯源元数据）、``SessionLayout``\ 和可序列化的 ``Plan``\ 。
   * - ``crates/cosim-runtime/src/session.rs``\ 、``node.rs``\ 、``probe.rs``
     - 会话资源、节点类型状态、依赖租约、就绪探测和 verdict。
   * - ``crates/cosim-runtime/src/process.rs``\ 、``resource.rs``\ 、``disk.rs``\ 、``manifest.rs``
     - 进程组、文件和锁的所有者、镜像创建与 overlay、异常退出后的 ``clean``\ 。

公开接口
---------

- ``cosim-topology``\ 公开 ``load``\ 、``load_overlays``\ 、``load_image_recipe``\ 、``graph``\ 和 ``schema``\ ；校验后的类型根据 ``DeviceContext``\ 和 ``VhostContext``\ 渲染启动参数。
- ``cosim-runtime``\ 公开 ``plan``\ 、``run``\ 、``clean``\ 、``prepare_image_recipes``\ 、``check_assets``\ 、``RunOptions``\ 、``Shutdown``\ 和 ``Event``\ 。
- ``Plan``\ 记录程序、参数、环境、依赖、就绪探测、共享内存区域、磁盘目标和锁文件路径，``cosim run --dry-run``\ 打印的就是它。

扩展点：适配器与命令模板
-------------------------

- 所有设备后端统一使用 ``TemplateDevice`` 模板适配器：无论是 ``gem5``、``rocjitsu`` 设备配方，还是声明式 ``qemu-device``\ （开启 ``qmp: true``），均通过 YAML ``command`` 或 ``argv`` 渲染参数，不硬编码特定后端。
- 就绪条件由 ``Probe``\ 表达：日志标记、Unix socket 存在和 QMP 协商；适配器按顺序返回这些探测。
- vHost kind 通过 YAML ``command``\ 模板渲染 QEMU 参数；``kinds``\ 中 ``role: device``\ 的 kind 提供 ``argv``\ 或 ``command``\ ，并至少配置 ``ready_log`` 或 ``qmp: true``。
- ``runtime.argv``\ 或 ``runtime.command``\ 可以替换任何设备适配器生成的命令，但必须自己保证就绪探测和资源约定。

接入新模型的步骤
-----------------

1. 在 ``resources/simulators/<name>/`` 中声明模拟器构建与运行配方（完整步骤见 :ref:`contrib-add-simulator`）。
2. 在 ``resources/devices/<category>/<device>/`` 中维护 ``device.toml``\ （PCI、``[compute]``、``[guest]``）与 ``<simulator>.yaml`` 配方。
3. 在 ``resources/machines/`` 中添加引用该设备的机器样例，并运行 ``cosim validate`` 与 ``cosim run --dry-run`` 检查渲染结果。
4. 仅当新模型需要新的就绪协议或底层资源原语时，才需扩展 ``crates/cosim-topology/src/adapter/`` 并补充 Rust 测试。

依赖与安全规则
---------------

- YAML 语法与合并键由 ``serde_yaml_ng``\ 处理，Serde 负责类型反序列化。
- MiniJinja 渲染参数模板，Schemars 生成 JSON Schema，``parse-size``\ 解析大小表达式。
- Tokio 在单个线程上运行会话，``futures-util``\ 并发推进各进程节点，``nix``\ 提供进程组信号、页大小和文件系统统计接口。
- 项目的 Rust crate 从工作区继承 ``unsafe_code = "forbid"``\ ；设备模型通过适配器边界接入，不在启动器内直接操作模型内部状态。
- 检查命令：``just check-cosim``\ 运行格式、clippy 和单元测试，``just test-cosim-integration``\ 运行真实进程与磁盘的集成测试。

源码与依据
-----------

- 三个 crate 的清单与依赖：``crates/cosim-cli/Cargo.toml``\ 、``crates/cosim-runtime/Cargo.toml``\ 、``crates/cosim-topology/Cargo.toml``\ 。
- 适配器实现：``crates/cosim-topology/src/recipe.rs``\ 、``crates/cosim-topology/src/adapter/template.rs``\ 。
- 运行库导出：``crates/cosim-runtime/src/lib.rs``\ 。
- Rust 规范：``docs/zh/contributing/rust_guidelines.rst``\ 。

相关页面
---------

- :doc:`yaml_pipeline`\ ：适配器在计划生成阶段的作用。
- :ref:`ref-device-adapters`\ ：设备适配器契约的唯一事实源。
- :ref:`arch-components`\ ：组件与职责的系统视图。
- :ref:`contrib-rust-guidelines`\ ：Rust 代码与提交规范。
