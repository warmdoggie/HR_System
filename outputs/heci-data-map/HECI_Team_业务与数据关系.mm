<?xml version='1.0' encoding='utf-8'?>
<map version="1.0.1">
  <node ID="HECI_ROOT" TEXT="HECI Team：经营目标下的组织人力与数据关系" STYLE="bubble">
    <node TEXT="核心：要多少人｜花多少钱｜产出多少；同期间、同组织、同口径互相校验" />
    <node ID="branch_goal" TEXT="经营目标与口径" FOLDED="true">
      <node ID="target" TEXT="经营目标与对标标准【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：组织 × 期间 × 指标 × 目标版本" />
        <node TEXT="需要字段：目标指标；目标值（可空）；适用组织/业务；适用期间；调研依据；年度目标版本" />
        <node TEXT="责任人：经营负责人、财务、HRD" />
        <node TEXT="来源：用户最初要求；框架§2 P1；当前目标维护" />
        <node TEXT="关联规则：先确定业务定义和计算公式，再补目标值；空值代表待确定，不等于0；目标覆盖经营、人效、成本规划控制" />
        <node TEXT="当前范围：当前可维护收入、人均收入、成本率三项月度目标；完整年度分解与业务级目标待补。" />
        <node TEXT="关联到 批准编制与测算依据：组织 + 目标期间 + 测算依据；目标倒推或工时/比例测算编制；标准待定时不能自动算出可靠人数">
          <arrowlink DESTINATION="hc" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="metric" TEXT="指标字典与预警口径【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：指标编码 × 口径版本" />
        <node TEXT="需要字段：指标编码/名称；业务定义；公式及分子分母；数据来源；统计周期；责任部门；口径版本；预警阈值（待确认）" />
        <node TEXT="责任人：HR与财务共同确认" />
        <node TEXT="来源：框架§3.4、§7.1；工具表《指标字典》13项" />
        <node TEXT="关联规则：口径在前，阈值可在调研后补充；各报表使用同一口径；资料中的建议阈值不自动成为公司批准标准" />
        <node TEXT="当前范围：已存13项V1.0指标字典；并非13项都已有计算所需数据，完整阈值配置与口径变更重算待补。" />
        <node TEXT="关联到 经营目标与对标标准：指标编码 + 口径版本；目标与实际必须使用同一指标定义">
          <arrowlink DESTINATION="target" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人数、成本与人效计算：指标编码 + 口径版本；用统一公式计算，不由各页面自行定义">
          <arrowlink DESTINATION="kpi" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
    </node>
    <node ID="branch_base" TEXT="统一数据底盘" FOLDED="true">
      <node ID="org" TEXT="组织与成本中心映射【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：组织编码；历史以生效期间区分" />
        <node TEXT="需要字段：组织编码/名称；上级组织；组织层级/属性；业务线；成本中心映射；负责人；生效起止；状态" />
        <node TEXT="责任人：HRBP维护组织，财务确认成本中心" />
        <node TEXT="来源：框架§3.2 DIM_ORG；工具表中的组织编码/名称" />
        <node TEXT="关联规则：同一编码不能随意改换含义；历史归属按当期有效组织追溯；财务成本中心与HR组织必须明确映射" />
        <node TEXT="当前范围：当前已有组织编码/名称和授权；组织树、有效期、成本中心映射待补。" />
        <node TEXT="关联到 经营目标与对标标准：组织编码 + 适用期间；年度/月度目标归到对应组织">
          <arrowlink DESTINATION="target" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 批准编制与测算依据：组织编码 + 版本生效期间；批准编制属于明确组织，不能用同名部门混接">
          <arrowlink DESTINATION="hc" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人员月度归属与在册快照：组织编码 + 当月有效组织；保留员工当月归属">
          <arrowlink DESTINATION="snapshot" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人级人工成本实际数：组织编码 + 费用归属期间；每笔费用归到统一组织；集体待分配费用也必须有组织">
          <arrowlink DESTINATION="cost" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 财务账与编码映射：财务成本中心 ↔ HR组织编码 + 有效期间；对账前先统一组织映射">
          <arrowlink DESTINATION="finance" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 经营实际产出：组织编码 + 当期有效归属；经营实际数归属与成本组织口径一致">
          <arrowlink DESTINATION="output" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="job" TEXT="岗位与职级标准【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：岗位编码 × 职级 × 生效期间" />
        <node TEXT="需要字段：岗位编码/名称；岗位序列；职级编码；是否关键岗；标准配置；职级薪酬中位值；标准工时；生效起止" />
        <node TEXT="责任人：HRBP、薪酬及岗位负责人" />
        <node TEXT="来源：框架§3.2 DIM_POSITION / DIM_JOB_LEVEL" />
        <node TEXT="关联规则：测算编制和预算使用同一岗位职级；实际薪酬与职级中位值用途不同；岗位编码是关联依据，名称用于展示" />
        <node TEXT="当前范围：当前编制/人员使用岗位与职级文本，并留导入岗位编码；独立岗位职级字典和标准版本待补。" />
        <node TEXT="关联到 批准编制与测算依据：岗位编码 + 职级 + 有效期间；岗位配置、工时和标准人效提供测算依据">
          <arrowlink DESTINATION="hc" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人员月度归属与在册快照：岗位编码/名称 + 职级 + 月份；人员归属与岗位编制对齐">
          <arrowlink DESTINATION="snapshot" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 年度人员预算测算：职级 + 标准有效期间；新增编制用薪酬中位值；当前模板为统一标准简化法">
          <arrowlink DESTINATION="annual" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="employee" TEXT="员工档案【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：唯一工号" />
        <node TEXT="需要字段：工号/姓名；用工性质/员工状态；入离职日期；当前归属；直接上级；工作地；工资标准；社保公积金基数" />
        <node TEXT="责任人：HR专员、薪酬专员" />
        <node TEXT="来源：框架§3.2 DIM_EMPLOYEE" />
        <node TEXT="关联规则：工号是人员关联键，不以姓名作为唯一键；当前档案不能覆盖过去月份的归属；外包与实习是否占编须单独设置" />
        <node TEXT="当前范围：当前员工主档只有工号、姓名；更多用工、日期、薪酬基数字段待补。敏感证件资料尚未采集。" />
        <node TEXT="关联到 人员月度归属与在册快照：工号 + 月份；同一人跨月保存多个快照">
          <arrowlink DESTINATION="snapshot" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 年度人员预算测算：工号/人员清单 + 适用年度；现有人员用实际薪酬；当前完整拆分测算待补">
          <arrowlink DESTINATION="annual" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 入转调薪晋离异动流水：工号 + 异动事件；事件属于唯一员工，姓名只展示不作为关联键">
          <arrowlink DESTINATION="movement" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="period" TEXT="期间与考勤口径【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：月份 YYYY-MM" />
        <node TEXT="需要字段：年度/季度/月；日历天数；应出勤工作日；预算期间标识；关账状态" />
        <node TEXT="责任人：财务、HR" />
        <node TEXT="来源：框架§3.2 DIM_PERIOD；用户要求按月" />
        <node TEXT="关联规则：所有数据先对齐期间；月均人数用在册人数，FTE用工作日；已有业务记录的月份不可直接改日期" />
        <node TEXT="当前范围：当前有经营月份和关账；工作日逐人填在快照中，完整期间日历和每日在册数据待补。" />
        <node TEXT="关联到 经营目标与对标标准：年度/月度期间 + 目标适用期；同期间目标与实际才能比较">
          <arrowlink DESTINATION="target" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 批准编制与测算依据：月份 + 编制生效期间；控制编制在何时有效、可占用">
          <arrowlink DESTINATION="hc" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人员月度归属与在册快照：月份 + 应出勤口径；月初/月末与工作日统一时间基准">
          <arrowlink DESTINATION="snapshot" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人级人工成本实际数：费用归属月份；按月归集与关账，不把支付日直接当归属期">
          <arrowlink DESTINATION="cost" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 经营实际产出：营业收入/产值归属月份；经营收入、人数、成本按同期间比较">
          <arrowlink DESTINATION="output" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="item" TEXT="十类成本与明细科目【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：科目编码 × 科目版本/有效期" />
        <node TEXT="需要字段：一二三级科目；成本性质；是否法定；承担方；是否分摊；计提规则；有效期" />
        <node TEXT="责任人：财务与薪酬共同维护" />
        <node TEXT="来源：框架§4；工具表《成本科目字典》" />
        <node TEXT="关联规则：第1—9类为直接人工，第1—10类为全口径；个人代扣费用不计企业人工成本；按科目层级汇总" />
        <node TEXT="当前范围：当前有10类及企业承担明细编码；完整科目层级、成本性质及计提规则配置待补。" />
        <node TEXT="关联到 人级人工成本实际数：科目编码 + 企业承担/分摊属性；识别成本大类、直接/全口径及承担方">
          <arrowlink DESTINATION="cost" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 财务账与编码映射：财务科目 ↔ 人工成本科目 + 层级；对账前先统一成本科目范围">
          <arrowlink DESTINATION="finance" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="biz" TEXT="业务对象与归属【待补齐】" FOLDED="true">
        <node TEXT="数据粒度：业务/渠道/项目/产线编码 × 生效期间" />
        <node TEXT="需要字段：业务编码/名称；对象类型；所属组织；业务线/渠道；负责人；成本归属；生效起止" />
        <node TEXT="责任人：业务负责人、财务" />
        <node TEXT="来源：框架§3.3 FACT_BUSINESS、§6.5；实现五维关联的补充设计" />
        <node TEXT="关联规则：业务名称统一编码后，人员投入与业务收入才能稳定关联；业务对象不是员工所在部门的简单替代" />
        <node TEXT="当前范围：当前投入和收入使用业务名称文本；独立业务对象字典及层级待补。" />
        <node TEXT="关联到 人员在业务中的投入占比：业务对象编码 + 有效期间；明确投入到哪个渠道、项目或产线">
          <arrowlink DESTINATION="allocation" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 经营实际产出：业务对象编码 + 月份 + 组织；实际收入与投入使用同一个业务对象">
          <arrowlink DESTINATION="output" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
    </node>
    <node ID="branch_plan" TEXT="编制与预算" FOLDED="true">
      <node ID="hc" TEXT="批准编制与测算依据【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：组织 × 月份 × 岗位 × 职级 × 编制版本" />
        <node TEXT="需要字段：编制人数；测算方法；目标/历史人效/工时依据；草案/审批中/生效状态；批准依据；批准人/时间" />
        <node TEXT="责任人：部门负责人、HRBP、HRD" />
        <node TEXT="来源：框架§2 P2；工具表《编制台账模板》" />
        <node TEXT="关联规则：目标倒推法、比例法、工时法按岗位适用；无生效编制不得招聘；可招聘=max(0,批准编制−占编在岗−剩余招聘占编)，逐岗位求和" />
        <node TEXT="当前范围：当前支持导入批准结果、草案留存、缺口/超编和招聘约束；自动测算与多级审批待补。" />
        <node TEXT="关联到 年度人员预算测算：组织 + 岗位 + 职级 + 编制版本；编制决定年度规划人数和新增缺口">
          <arrowlink DESTINATION="annual" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 批准月度预算：组织 + 月份 + 岗位 + 职级 + 生效编制版本；预算必须有生效编制依据，换编制版本后重确认">
          <arrowlink DESTINATION="budget" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 招聘需求、占编与到岗：编制单元ID + 当月可用名额；招聘申请占编、取消释放、入职逐人核销">
          <arrowlink DESTINATION="recruit" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人数、成本与人效计算：组织 + 月份 + 岗位 + 职级 + 生效编制版本；提供M05编制达成率的批准编制分母，与同口径在编快照比较；批准编制为0时不强算比率">
          <arrowlink DESTINATION="kpi" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="annual" TEXT="年度人员预算测算【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：组织 × 年度 × 岗位 × 职级 × 参考版本" />
        <node TEXT="需要字段：批准编制依据；现有在编；实际工资；新增人数；职级中位值；企业费率；福利预算；招聘预算；年度测算合计" />
        <node TEXT="责任人：薪酬、HRBP、财务" />
        <node TEXT="来源：框架§2 P3/P4；工具表《人员预算测算表》" />
        <node TEXT="关联规则：蓝图要求现有人按实际薪酬、新增按职级中位值；测算是规划参考；年度金额不自动除以12当作批准月预算" />
        <node TEXT="当前范围：当前按模板单一月薪标准×编制×(1+费率)×12，再加福利招聘预算；现有与新增分开测算尚未实现。" />
        <node TEXT="关联到 批准月度预算：组织/岗位/职级 + 年度到月度分解方案 + 批准；需另行分解和批准；不是自动年度金额÷12">
          <arrowlink DESTINATION="budget" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="budget" TEXT="批准月度预算【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：组织 × 月份 × 岗位 × 职级 × 预算版本；蓝图需扩到科目" />
        <node TEXT="需要字段：关联生效编制版本；批准月度金额；预算版本；科目明细；批准依据；调整原因/批准人/时间" />
        <node TEXT="责任人：财务、HRD、部门负责人" />
        <node TEXT="来源：框架§2 P3/P4、§3.3 FACT_BUDGET；新增MVP月预算模板" />
        <node TEXT="关联规则：编制是预算前置；编制版本改变后预算需重新确认；批准月预算与当月实际同口径比较" />
        <node TEXT="当前范围：当前岗位职级层级月预算可导入、留版本；尚未按成本科目拆预算，预算编制/调剂审批待补。" />
        <node TEXT="关联到 预算执行与偏差结果：组织 + 月份 + 批准预算版本；提供当期批准预算；实际发生不会自动改写批准预算">
          <arrowlink DESTINATION="execution" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="execution" TEXT="预算执行与偏差结果【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：组织 × 月份；后续细化到岗位/科目" />
        <node TEXT="需要字段：批准预算；实际成本；差异额；执行率；累计数；偏差原因" />
        <node TEXT="责任人：财务、HRBP" />
        <node TEXT="来源：框架§2 P9、§6预算执行表" />
        <node TEXT="关联规则：预算与实际是两份事实，比较形成第三份结果；预算结余=批准预算−实际成本；预算不完整或分母无效时不强算执行率" />
        <node TEXT="当前范围：当前组织月度对比已实现；岗位/科目执行差异、累计进度和滚动预测待补。" />
      </node>
      <node ID="version" TEXT="编制与预算版本历史【已实现】" FOLDED="true">
        <node TEXT="数据粒度：编制或预算业务单元 × 版本号" />
        <node TEXT="需要字段：版本号；当时人数/金额；关联编制版本；依据；记录时间；生效状态" />
        <node TEXT="责任人：HRBP、财务" />
        <node TEXT="来源：框架§1.3、§7.3；当前版本历史" />
        <node TEXT="关联规则：历史版本只读；同版本内容变化不允许覆盖；旧版本重报不重新激活" />
        <node TEXT="当前范围：当前保留编制、预算版本记录，页面可查；正式审批链和图形化版本差异待补。" />
        <node TEXT="关联到 批准编制与测算依据：编制业务单元 + 版本；留存历次批准或草案，不覆盖历史">
          <arrowlink DESTINATION="hc" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 批准月度预算：预算业务单元 + 版本 + 编制版本；保存当时金额和编制依据">
          <arrowlink DESTINATION="budget" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
    </node>
    <node ID="branch_people" TEXT="人员与招聘" FOLDED="true">
      <node ID="snapshot" TEXT="人员月度归属与在册快照【已实现】" FOLDED="true">
        <node TEXT="数据粒度：工号 × 月份；当前每人每月一个主要组织" />
        <node TEXT="需要字段：工号；月份；组织；岗位；职级；月初在册；月末在册；是否计编；在岗工作日；应出勤工作日" />
        <node TEXT="责任人：HR专员、HRBP" />
        <node TEXT="来源：原花名册/考勤；新增MVP《人员月度快照》" />
        <node TEXT="关联规则：档案说当前是谁，快照说明当月属于哪里；月末在册与是否计入编制独立；缺失标记不按0或满月补齐" />
        <node TEXT="当前范围：当前支持模板导入和月初/月末/FTE口径；月内跨组织分段及日级快照待补。" />
        <node TEXT="关联到 批准编制与测算依据：月份 + 组织 + 岗位 + 职级 + 计编标记；在编人数与批准编制比对，得出缺口和超编">
          <arrowlink DESTINATION="hc" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人级人工成本实际数：月份 + 组织编码 + 工号；成本校验员工当月归属；不能只用当前档案归属">
          <arrowlink DESTINATION="cost" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人员在业务中的投入占比：工号 + 月份 + 组织；一个人的当月快照可对应多项业务投入">
          <arrowlink DESTINATION="allocation" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人数、成本与人效计算：组织 + 月份 + 统计口径；提供月初/月末人数、在编数和工作日投入">
          <arrowlink DESTINATION="kpi" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="movement" TEXT="入转调薪晋离异动流水【待补齐】" FOLDED="true">
        <node TEXT="数据粒度：工号 × 异动事件 × 生效日期" />
        <node TEXT="需要字段：异动类型/日期；前后组织/岗位/职级；前后薪酬；原因；批准依据；主动/被动离职" />
        <node TEXT="责任人：HR专员、HRBP" />
        <node TEXT="来源：框架§2 P6、§3.3 FACT_MOVEMENT；工具表《人员异动记录表》" />
        <node TEXT="关联规则：事件按生效日影响当期及后期快照；不把员工当前部门直接套到全部历史成本；离职日期与当月成本都保留" />
        <node TEXT="当前范围：原始表单已有，完整异动导入、月内分段与离职率计算尚未实现。" />
        <node TEXT="关联到 人员月度归属与在册快照：工号 + 生效日期；异动事件生成或解释当月归属与在册变化；完整处理待补">
          <arrowlink DESTINATION="snapshot" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人数、成本与人效计算：工号 + 离职日期 + 主动/被动类型；离职率需异动来源，当前尚未形成计算链">
          <arrowlink DESTINATION="kpi" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="recruit" TEXT="招聘需求、占编与到岗【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：招聘需求编号 → 指定编制单元 → 入职工号" />
        <node TEXT="需要字段：需求人数；已占编/剩余名额；申请依据；申请时编制版本；招聘渠道；到岗日期/人数；招聘费用；到岗周期" />
        <node TEXT="责任人：招聘专员、HRBP、部门负责人" />
        <node TEXT="来源：框架§2 P5、§3.3 FACT_RECRUIT" />
        <node TEXT="关联规则：申请先锁定岗位可用编制；取消释放剩余占用；到岗逐人核销并关联人员快照" />
        <node TEXT="当前范围：当前可申请占编、取消、登记入职并防止并发超占；申请时版本引用、候选人/渠道/周期及完整招聘费用关联待补。" />
        <node TEXT="关联到 员工档案：入职工号 + 到岗记录；从招聘需求追到实际到岗人员">
          <arrowlink DESTINATION="employee" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人员月度归属与在册快照：编制单元的月份/组织/岗位/职级 + 工号；到岗建立月度快照，补齐在册及出勤口径">
          <arrowlink DESTINATION="snapshot" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人数、成本与人效计算：岗位序列 + 期间 + 招聘费用 + 到岗人数；招聘成本指标需费用与到岗关联，当前尚未完整实现">
          <arrowlink DESTINATION="kpi" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
    </node>
    <node ID="branch_cost" TEXT="成本归集与财务核对" FOLDED="true">
      <node ID="cost" TEXT="人级人工成本实际数【已实现】" FOLDED="true">
        <node TEXT="数据粒度：业务余额：月份 × 组织 × 工号 × 科目" />
        <node TEXT="需要字段：人/月/科目；企业承担金额；工资/社保/凭证/计提来源；来源业务批次；导入批次；原文件行号；更正依据" />
        <node TEXT="责任人：薪酬专员、财务" />
        <node TEXT="来源：框架§3.3 FACT_COST_ACTUAL、§4；工具表《人工成本明细导入模板》" />
        <node TEXT="关联规则：工资按税前应发；社保公积金取企业承担额；中文同业务键重报更正余额，不把报送金额重复累加；原记录及差额可追溯" />
        <node TEXT="当前范围：当前人级成本、批次溯源与差额更正已接通；新成本测试请用中文模板，旧来源ID格式仍是独立兼容口径。" />
        <node TEXT="关联到 预算执行与偏差结果：组织 + 月份；岗位/职级需借人员快照归集；提供同口径实际成本；当前主要组织汇总对比，岗位/科目执行差异待补">
          <arrowlink DESTINATION="execution" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 对账差异与处理闭环：月份 + 统一组织 + 统一科目；人级台账汇总为系统金额，差异可向下追人">
          <arrowlink DESTINATION="recon" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 业务人力投入与分配成本结果：月份 + 组织 + 工号；提供个人完整成本，不决定个人的业务投入比例">
          <arrowlink DESTINATION="businesscost" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人数、成本与人效计算：组织 + 月份 + 成本口径；提供组织级全口径、直接人工及人均成本分子；业务级成本需经过投入比例分配">
          <arrowlink DESTINATION="kpi" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="accrual" TEXT="计提、暂估与冲回【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：组织 × 月份 × 人员/费用对象 × 科目 × 来源单据" />
        <node TEXT="需要字段：费用归属期；计提/暂估标记；原凭证；冲回月份；冲回依据；替代实际数" />
        <node TEXT="责任人：财务、薪酬" />
        <node TEXT="来源：框架§4.2、§2 P7" />
        <node TEXT="关联规则：年终奖等按权责发生制归属期间；未到账费用须标暂估，实际到账后冲回更正；不把现金支付期自动当费用归属期" />
        <node TEXT="当前范围：当前可保存来源和负数更正并要求依据；自动计提规则、跨期冲回链及暂估清单待补。" />
        <node TEXT="关联到 人级人工成本实际数：费用归属月 + 科目 + 人员/组织 + 原凭证；计提、暂估及冲回形成成本流水">
          <arrowlink DESTINATION="cost" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="shared" TEXT="集体费用归人分摊规则【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：分摊来源费用 × 月份 × 接收组织/人员 × 规则版本" />
        <node TEXT="需要字段：源费用金额；适用范围；分摊依据（人数/工时/面积等）；规则；接收人；分摊金额；尾差；依据" />
        <node TEXT="责任人：财务经理、HRBP" />
        <node TEXT="来源：框架§4.2、§5.1分摊规则" />
        <node TEXT="关联规则：无工号费用先留待分配；按批准依据分到人后总额必须守恒；与“个人在多个业务的投入比例”是两类关系" />
        <node TEXT="当前范围：当前第10类可暂空工号并单列待分配；集体费用自动分到人的规则执行器待补。" />
        <node TEXT="关联到 人级人工成本实际数：源分摊费用 + 接收工号 + 月份 + 科目；集体费用按依据分到人，总额不变；规则执行待补">
          <arrowlink DESTINATION="cost" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="finance" TEXT="财务账与编码映射【待补齐】" FOLDED="true">
        <node TEXT="数据粒度：财务成本中心 × 月份 × 财务科目 × 来源凭证" />
        <node TEXT="需要字段：财务账金额；会计期间；成本中心；财务科目；HR组织映射；人工成本科目映射；承担方/计提口径" />
        <node TEXT="责任人：财务" />
        <node TEXT="来源：框架§5.1、§7.7；财务成本中心映射要求" />
        <node TEXT="关联规则：先把组织、科目、期间和企业承担口径对齐；汇总财务账不伪装成人级明细；映射不明时列异常" />
        <node TEXT="当前范围：当前尚无财务账导入及映射模型。" />
        <node TEXT="关联到 对账差异与处理闭环：月份 + 映射组织 + 映射科目；提供同口径财务账金额">
          <arrowlink DESTINATION="recon" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="recon" TEXT="对账差异与处理闭环【待补齐】" FOLDED="true">
        <node TEXT="数据粒度：月份 × 统一组织 × 统一成本科目" />
        <node TEXT="需要字段：系统金额；财务账金额；差异额/差异率；原因分类；状态；处理说明；经办人/时间" />
        <node TEXT="责任人：财务、薪酬、HRBP" />
        <node TEXT="来源：工具表《对账差异记录表》；框架§5.4、§7.6" />
        <node TEXT="关联规则：差异额=系统金额−财务金额；系统金额由人级台账汇总产生；财务为0时差异率不强算；差异回查明细并记录原因" />
        <node TEXT="当前范围：当前只具备预算与实际对比；财务账对账、差异状态处理尚未开发。" />
      </node>
    </node>
    <node ID="branch_business" TEXT="业务投入与经营产出" FOLDED="true">
      <node ID="allocation" TEXT="人员在业务中的投入占比【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：工号 × 月份 × 组织 × 业务对象" />
        <node TEXT="需要字段：当月人员归属；业务/渠道；投入占比；工时依据；生效期间；确认人" />
        <node TEXT="责任人：业务负责人、HRBP" />
        <node TEXT="来源：用户五维分析要求；框架§6.5；为人到业务的多对多关系补充桥表" />
        <node TEXT="关联规则：同一人在同月可参与多个业务；比例完整合计100%才分配业务成本；个人成本和FTE按比例分，尾差守恒" />
        <node TEXT="当前范围：当前可在基础资料维护比例，已有业务成本下钻；投入数据批量导入和工时来源待补。" />
        <node TEXT="关联到 业务人力投入与分配成本结果：月份 + 组织 + 工号 + 业务对象；用已确认且合计100%的比例分配个人成本与FTE">
          <arrowlink DESTINATION="businesscost" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="businesscost" TEXT="业务人力投入与分配成本结果【已实现】" FOLDED="true">
        <node TEXT="数据粒度：组织 × 月份 × 工号 × 业务对象" />
        <node TEXT="需要字段：个人完整成本；确认投入占比；分配成本；分配FTE；去重参与人数；待分配金额" />
        <node TEXT="责任人：由成本、人员快照及投入比例计算" />
        <node TEXT="来源：用户五维到人要求；当前业务分配计算" />
        <node TEXT="关联规则：投入比例是输入，分配成本是结果；各业务分配加待分配合计必须等于原成本；比例不齐全时不擅自分摊" />
        <node TEXT="当前范围：当前计算人员业务成本、FTE和明细，保留待分配及尾差；业务收入仍来自独立经营数据。" />
        <node TEXT="关联到 业务投入维度：月份 + 组织 + 业务对象；汇总业务投入人数、FTE和分配成本，并下钻到人">
          <arrowlink DESTINATION="business_analysis" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人数、成本与人效计算：组织 + 月份 + 业务对象 + 成本/投入口径；提供业务级已分配成本和投入FTE；业务收入须匹配同组织、月份和业务，不能直接把原始人级成本当业务成本">
          <arrowlink DESTINATION="kpi" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="output" TEXT="经营实际产出【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：组织 × 月份 × 业务对象" />
        <node TEXT="需要字段：营业收入；毛利；产值；订单量；客户数；来源系统/凭证；数据版本" />
        <node TEXT="责任人：财务、业务负责人" />
        <node TEXT="来源：框架§3.3 FACT_BUSINESS、§5.1、§6.5" />
        <node TEXT="关联规则：实际产出和经营目标分开保存；缺收入不是0；按组织和业务对齐成本；部门收入不能自动平均当成个人业绩" />
        <node TEXT="当前范围：当前可手工维护组织×业务月收入；原资料中的毛利/产量/订单/客户及经营数据导入待补。" />
        <node TEXT="关联到 业务投入维度：月份 + 组织 + 业务对象；按同口径业务收入/产出计算效率；不自动均摊个人收入">
          <arrowlink DESTINATION="business_analysis" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人数、成本与人效计算：组织/业务 + 月份 + 收入/产出指标；提供收入及产出实际值">
          <arrowlink DESTINATION="kpi" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
    </node>
    <node ID="branch_analysis" TEXT="五维分析与指标" FOLDED="true">
      <node ID="org_analysis" TEXT="组织维度【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：公司 → 事业部/渠道 → 部门 → 岗位 → 个人" />
        <node TEXT="需要字段：编制/在编/缺口/超编；人工成本及结构；预算执行；收入与人效；人员成本来源" />
        <node TEXT="责任人：管理层、部门负责人、HRBP" />
        <node TEXT="来源：框架§6.1/§6.2" />
        <node TEXT="关联规则：上层只由当期明细汇总；部门间超编不能互相抵消；点击汇总沿组织、人员追到成本来源" />
        <node TEXT="当前范围：当前可按授权部门查看和下钻到人；完整组织树多层级汇总待补。" />
      </node>
      <node ID="time_analysis" TEXT="时间维度【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：年 → 季 → 月；日/周按数据源支持" />
        <node TEXT="需要字段：月度趋势；同比/环比；累计预算/实际；事件标记；滚动预测" />
        <node TEXT="责任人：管理层、财务、HRBP" />
        <node TEXT="来源：框架§6.3" />
        <node TEXT="关联规则：金额可按期累计，人数不能把月末数直接相加；年度人效/平均人数口径需另行确认；无历史数据不虚构趋势" />
        <node TEXT="当前范围：当前可看已建立月份的成本与预算；完整同环比、滚动预测与事件标记待补。" />
      </node>
      <node ID="people_analysis" TEXT="人员维度【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：人员/岗位/职级/用工性质 → 工号 → 成本科目" />
        <node TEXT="需要字段：在册/在编/FTE；用工结构；人级成本流水；司龄/学历/关键岗；离职指标" />
        <node TEXT="责任人：HR、HRBP、部门负责人" />
        <node TEXT="来源：框架§6.4" />
        <node TEXT="关联规则：编制人数、在册人数、投入FTE不能混为一项；人级明细须用当月快照判断归属" />
        <node TEXT="当前范围：当前人级成本及快照可查；更多结构字段和离职分析待补。" />
      </node>
      <node ID="cost_analysis" TEXT="成本维度【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：成本大类 → 明细科目 → 来源记录 → 个人" />
        <node TEXT="需要字段：直接人工；分摊费用；全口径成本；科目占比；人均成本；单据及更正差额" />
        <node TEXT="责任人：财务、薪酬、HRBP" />
        <node TEXT="来源：框架§4、§6.4" />
        <node TEXT="关联规则：总账=各组织汇总=直接人工+分摊；待分配费用单列；无人员依据时不编造人级费用" />
        <node TEXT="当前范围：当前成本科目、人员及来源可查；完整科目层级、自动异常规则和财务勾稽待补。" />
      </node>
      <node ID="business_analysis" TEXT="业务投入维度【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：业务/渠道/项目/产线 → 投入人员 → 人级成本" />
        <node TEXT="需要字段：去重参与人数；投入FTE；分配人工成本；收入/毛利/产量；成本率/单位产出" />
        <node TEXT="责任人：业务负责人、财务、HRBP" />
        <node TEXT="来源：框架§6.5" />
        <node TEXT="关联规则：人数跨业务不可直接相加；同一组织+月份+业务对齐投入与收入；成本能下钻到人，不等于个人产出已被计量" />
        <node TEXT="当前范围：当前业务比例分配与人级成本下钻可用；项目/产线等更多产出模型待补。" />
      </node>
      <node ID="kpi" TEXT="人数、成本与人效计算【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：指标 × 组织/业务 × 期间 × 口径版本" />
        <node TEXT="需要字段：M01期末人数；M02月平均人数；M03精确平均人数；M04 FTE；M05编制达成率；C01全成本/C02直接成本/C03人均成本；P01成本率/P02人均营收/P03元成本产出/P04离职率；R01招聘成本" />
        <node TEXT="责任人：HR与财务共同负责" />
        <node TEXT="来源：工具表《指标字典》13项" />
        <node TEXT="关联规则：月平均人数=(月初+月末)/2；FTE=Σ(在岗工作日/应出勤工作日)；人均营收=营收/月平均人数；人均成本=全口径成本/月平均人数；成本率=全口径成本/营收；元人工成本产出=营收/全口径成本" />
        <node TEXT="当前范围：当前基础人数/成本及部分人效计算可用；M03/P04/R01缺所需数据链，P03独立展示待补。" />
        <node TEXT="关联到 经营目标与对标标准：组织/业务 + 期间 + 相同指标编码；实际用于对标，不自动改写目标；无标准则显示待确定">
          <arrowlink DESTINATION="target" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 组织维度：期间 + 组织层级/岗位/工号；同一数据集按不同维度观察，并回查对应明细">
          <arrowlink DESTINATION="org_analysis" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 时间维度：期间 + 年季月；同一数据集按不同维度观察，并回查对应明细">
          <arrowlink DESTINATION="time_analysis" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 人员维度：期间 + 工号/用工/职级；同一数据集按不同维度观察，并回查对应明细">
          <arrowlink DESTINATION="people_analysis" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 成本维度：期间 + 成本科目/来源；同一数据集按不同维度观察，并回查对应明细">
          <arrowlink DESTINATION="cost_analysis" STARTARROW="None" ENDARROW="Default" />
        </node>
        <node TEXT="关联到 业务投入维度：期间 + 业务对象/投入人员；同一数据集按不同维度观察，并回查对应明细">
          <arrowlink DESTINATION="business_analysis" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
    </node>
    <node ID="branch_control" TEXT="导入、权限与留痕" FOLDED="true">
      <node ID="import" TEXT="导入模板与来源批次【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：文件批次 × 类型 × 原工作表/行号" />
        <node TEXT="需要字段：文件名；上传人/时间；组织范围；预览行；新增/重复/更正；错误清单；入账状态" />
        <node TEXT="责任人：各数据责任人、管理员" />
        <node TEXT="来源：框架§5；原工具表8张工作表；当前新增人员快照与月预算模板" />
        <node TEXT="关联规则：预览不写入业务数，确认后整批提交；存在错误整批不入账；提交重校验权限、关账及数据变化" />
        <node TEXT="当前范围：当前五类中文导入、错误报告、重复/更正和来源追溯可用；原方案中的批次撤销入口尚未实现。" />
        <node TEXT="关联到 人级人工成本实际数：导入批次ID + 原文件行号 + 业务来源批次；从金额回查文件和来源记录">
          <arrowlink DESTINATION="cost" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="access" TEXT="组织权限与薪酬权限【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：账号 × 组织 × 薪酬授权" />
        <node TEXT="需要字段：可访问组织；薪酬明细授权；管理角色；导出权限；组织树继承；脱敏策略" />
        <node TEXT="责任人：管理员、HRD" />
        <node TEXT="来源：框架§7.2；用户便捷使用要求" />
        <node TEXT="关联规则：薪酬明细单独授权；撤权后旧预览/导出不能继续读取；权限跟数据关联，不只隐藏菜单" />
        <node TEXT="当前范围：当前精确组织授权、薪酬授权和导出留痕可用；组织树继承、区间脱敏、导出审批待补。" />
        <node TEXT="关联到 导入模板与来源批次：账号 + 组织 + 薪酬授权；预览、提交、旧批次查看均受数据权限约束">
          <arrowlink DESTINATION="import" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
      <node ID="audit" TEXT="关账、调整与操作记录【部分实现】" FOLDED="true">
        <node TEXT="数据粒度：月份/业务记录 × 操作事件" />
        <node TEXT="需要字段：关账状态；操作人/时间；修改前后值；批准依据；来源版本；调整原因" />
        <node TEXT="责任人：财务、管理员、HRD" />
        <node TEXT="来源：框架§7.3" />
        <node TEXT="关联规则：已关账数据不直接改写；编制预算历史只读；成本更正保留原始记录；业务调整与权限变更留痕" />
        <node TEXT="当前范围：当前关账限制、后台修改留痕及成本更正可追溯；正式调整单审批流程待补。" />
        <node TEXT="关联到 期间与考勤口径：月份 + 关账状态；关账后限制写入，有历史数据的月份不能改日期">
          <arrowlink DESTINATION="period" STARTARROW="None" ENDARROW="Default" />
        </node>
      </node>
    </node>
    <node TEXT="原表单与当前导入" FOLDED="true">
      <node TEXT="使用说明｜原工作簿填写说明｜不形成独立业务事实｜说明页可保留，当前导入自动寻找对应数据表头" />
      <node TEXT="指标字典｜指标字典与计算｜指标编码、公式、数据来源、责任部门｜已收录13项；不能当作13项均已出数" />
      <node TEXT="成本科目字典｜成本分类与明细科目｜大类及直接人工标记｜已收录十类和明细；完整层级/规则待补" />
      <node TEXT="编制台账模板｜批准编制与版本历史｜组织＋期间＋岗位＋职级＋版本｜当前支持中文导入" />
      <node TEXT="人员异动记录表｜异动事件及当月人员归属｜工号＋异动日期＋前后归属/薪酬｜当前尚未接入完整异动导入" />
      <node TEXT="人工成本明细导入模板｜人级成本台账｜期间＋组织＋工号＋科目｜当前支持中文导入及差额更正" />
      <node TEXT="人员预算测算表｜年度人员预算测算参考｜年度＋组织＋岗位＋职级＋参考版本｜当前可导入参考；不等于批准月预算" />
      <node TEXT="对账差异记录表｜财务对账及差异处理｜期间＋组织＋科目｜原表已有，当前系统未实现对账入口" />
      <node TEXT="人员月度快照（新增）｜月度在册、占编与FTE｜工号＋期间＋组织/岗位/职级｜为MVP补充的人员输入，当前支持导入" />
      <node TEXT="批准月度预算（新增）｜月度预算及编制前置依据｜期间＋组织＋岗位＋职级＋编制/预算版本｜原年度测算表无法替代，当前单独导入" />
      <node TEXT="业务实际与投入（待补模板）｜业务产出、人员业务比例｜期间＋组织＋业务；工号＋期间＋业务｜当前仅基础资料维护收入/比例，尚无专用批量导入" />
    </node>
    <node TEXT="13项指标" FOLDED="true">
      <node TEXT="M01｜期末人数｜月末按定义在册人数，不含待离职/外包｜月末快照｜可按标记计算" />
      <node TEXT="M02｜月平均人数｜（月初人数＋月末人数）÷2｜月初/月末快照｜可计算，缺标记则待补充" />
      <node TEXT="M03｜精确平均人数｜每日在册人数合计÷日历天数｜日级花名册/考勤｜字典已列，日级来源未接入" />
      <node TEXT="M04｜FTE｜Σ（在岗工作日÷应出勤工作日）｜考勤/当月快照｜可计算，用于投入，不替代人数" />
      <node TEXT="M05｜编制达成率｜计入编制的在岗人数÷批准编制数｜编制＋快照｜可校验在编/缺口/超编" />
      <node TEXT="C01｜全口径人工成本｜企业承担的第1—10类费用合计｜成本明细｜可计算" />
      <node TEXT="C02｜直接人工成本｜企业承担的第1—9类费用合计｜成本明细｜可计算" />
      <node TEXT="C03｜人均人工成本｜全口径人工成本÷月平均人数｜C01＋M02｜可计算，年度口径需另定" />
      <node TEXT="P01｜人工成本率｜全口径人工成本÷营业收入｜C01＋经营收入｜收入齐全且分母有效才计算" />
      <node TEXT="P02｜人均营收｜营业收入÷月平均人数｜经营收入＋M02｜收入/人数齐全才计算" />
      <node TEXT="P03｜元人工成本产出｜营业收入÷全口径人工成本｜经营收入＋C01｜口径已列，独立呈现待补" />
      <node TEXT="P04｜离职率｜期间离职人数÷月平均人数（区分主动/被动）｜异动＋M02｜完整异动来源待补" />
      <node TEXT="R01｜招聘成本｜期间招聘费用÷到岗人数（分岗位序列）｜招聘执行＋成本｜完整费用到需求/到岗关系待补" />
    </node>
    <node TEXT="整理依据与需确认事项" FOLDED="true">
      <node TEXT="用户最初要求：经营目标起点、编制前置、人×月×科目、五维到人、目标标准允许空白、先做一周MVP。" />
      <node TEXT="经营目标下组织人力管理系统框架方案.docx（V1.0讨论稿，§1—§8）" />
      <node TEXT="组织人力管理系统配套工具表单.xlsx（指标/科目字典与各业务模板）" />
      <node TEXT="实现状态：当前models.py、services.py、reports.py、importing.py及已交付页面；代码存在不等于已经完成真实业务验收。" />
      <node TEXT="目标标准、预警阈值、薪酬中位值需调研后补；不预设为0。" />
      <node TEXT="组织成本中心映射、科目映射和历史有效期需共同确认。" />
      <node TEXT="当前年度简化测算与蓝图现有/新增分开测算存在范围差异，需补齐后才能称预算编制闭环。" />
      <node TEXT="部门/业务收入不直接平均到个人；若要个人产出，需要额外可追溯的归属数据。" />
      <node TEXT="一周MVP先跑通真实部门的人数、成本、批准预算核对；多级审批和系统直连分期。" />
    </node>
  </node>
</map>