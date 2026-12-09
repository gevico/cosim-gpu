.. SPDX-License-Identifier: Apache-2.0

.. _gs-guest-image:

客户机镜像
==========

机器的 vHost 配置选择客户机镜像。镜像提供操作系统和软件栈，设备模型运行在独立的模拟器进程中。
所选驱动需要能够驱动配置中的设备。

镜像内容
--------

各个 ``resources/images/recipes/<id>/recipe.toml`` 拥有基础镜像、内核、软件包、
provisioning 输入和导出文件。目录标识发行版、版本、客户机架构、软件栈与软件版本；
模拟器后端不能唯一决定这些选择。

Ubuntu ROCm 示例安装 AMDGPU、ROCm，启用 root 串口登录并在启动时将 ``amdgpu`` 加入
黑名单；设备身份、固件与初始化脚本由设备资源在运行期通过 9p 挂载注入，保持 OS 镜像与
设备解耦。其他软件栈声明各自的安装要求。

复用已构建镜像
--------------

.. code-block:: bash

   just build-guest-image ubuntu/24.04/x86_64/rocm/7.0

命令校验并复用输入匹配的已有 bundle，否则构建。
输出位于 ``build/images/ubuntu/24.04/x86_64/rocm/7.0/``。
manifest 与磁盘必须保持配套，配方导出的独立内核也需要一起保留。
配方也可以选择从磁盘中安装的内核引导。

重建镜像
--------

构建器先用支持断点续传与重试的 ``curl`` 将远程基础云镜像预下载并校验到
``build/cache/packer/base/``，再由 Packer 启动 QEMU、Ansible 执行所选 provisioning
playbook。配方选择客户机架构、加速方式、内存和磁盘容量；当前执行环境（``COSIM_ENV``）
的加速设施、空间和软件仓库访问能力必须满足相应要求。QEMU 与镜像工具由
``just build-simulator qemu`` 构建。``build-all --machine <path>`` 会推导所需可执行
目标与镜像，详见 :doc:`install`。

.. code-block:: bash

   just check-guest-image ubuntu/24.04/x86_64/rocm/7.0
   just build-guest-image ubuntu/24.04/x86_64/rocm/7.0

所有 provisioning 输入都通过 ``provision.files`` 显式引用。
输入内容、playbook 与工具身份决定镜像复用；仅改变测试套件或回归配置，不重建输入仍一致的镜像。

Bundle 内容
-----------

.. list-table::
   :header-rows: 1

   * - 文件
     - 用途
   * - ``disk``
     - 配方声明格式的根磁盘。
   * - 可选的导出内核
     - ``result.kernel`` 声明的直接内核引导输入。
   * - ``manifest.json``
     - 输入身份、实际版本、镜像格式与产物哈希。
   * - ``result.files`` 输出
     - 配方选择的证据，如系统/软件包清单和编译器版本。
   * - 日志
     - Packer、Ansible 构建诊断。

校验与复用
----------

Bundle 校验检查身份、每个产物的哈希，以及通过 ``qemu-img`` 检查磁盘格式。
回归会话使用新的 overlay，工作负载不能修改已校验的基础磁盘。
镜像构建成功不能证明设备行为，还需单独运行所选测试配方：

构建完成后会在 ``build/cache/image-verification/`` 记录验证凭据。
启动时比较 manifest，以及产物的文件身份、大小、修改时间与变更时间；匹配时直接复用凭据。
凭据缺失或失效时执行完整校验，通过后刷新凭据。dry-run 执行校验，但不写入缓存。
校验期间发生文件变更时会拒绝通过，并且不会发布新的有效凭据。

``provision.yml``、``recipe.toml`` 或声明的构建输入发生变化时，启动器与 dry-run
镜像状态会提示配方已变更。已有且完整的镜像仍可运行，并保留其原始输入哈希和磁盘哈希。
需要构建当前配方时，执行 ``just build-guest-image <recipe-id>``。
新 manifest 除磁盘格式和产物列表外，还记录导出的内核；后续修改配方中的输出声明，
不会改变已有 bundle 的启动方式。没有内核记录的旧 manifest 使用当前配方的内核选择。

.. code-block:: bash

   just test-regression artifacts/image-regression \
       build/images/ubuntu/24.04/x86_64/rocm/7.0 \
       ubuntu-mi300x

runner 解析回归配置的机器与测试套件，验证客户机结果、环境和清理情况。
CI 复用、来源隔离与证据要求见 :ref:`contrib-ci`。

相关页面
--------

- :doc:`install`
- :doc:`first_session`
- :doc:`verify_guest`
- :ref:`ref-vhost-image-recipe`
- :ref:`contrib-ci`
