(() => {
  const dataElement = document.getElementById('overview-organization-data');
  if (!dataElement) return;
  const data = JSON.parse(dataElement.textContent);
  const departments = new Map(data.departments.map(row => [row.id, row]));
  const groupSelect = document.getElementById('network-group');
  const groupIds = [...new Set(data.members.map(member => member.department))];
  const teamIds = [...new Set(data.departments.map(group => group.team_id))];
  const money = new Intl.NumberFormat('zh-CN', {maximumFractionDigits:2});
  const charts = [];
  const styles = () => {
    const style = getComputedStyle(document.querySelector('.ov-dashboard'));
    const token = name => style.getPropertyValue(name).trim();
    return {ink:token('--ink'), muted:token('--muted'), surface:token('--surface'), line:token('--line'),
      colors:[token('--teal'), token('--chart-actual'), '#5b9b8f', '#c4a052', '#9276a6', '#708fa9']};
  };
  function chart(id, option) {
    const element = document.getElementById(id);
    if (!element) return null;
    const instance = echarts.init(element, null, {renderer:'svg'});
    const redraw = () => {
      instance.resize();
      instance.setOption(option(styles()), true);
    };
    new ResizeObserver(redraw).observe(element);
    charts.push(redraw);
    redraw();
    return instance;
  }
  const tooltip = colors => ({renderMode:'richText', confine:true, backgroundColor:colors.surface,
    borderColor:colors.line, textStyle:{color:colors.ink, fontSize:12}});
  const budgetElement = document.getElementById('overview-budget-components');
  if (budgetElement) {
    const components = JSON.parse(budgetElement.textContent);
    chart('overview-budget-ring', colors => ({
      animation:false, color:colors.colors, aria:{enabled:true},
      tooltip:{...tooltip(colors), formatter:params => `${params.name}：${money.format(params.value)} 元`},
      series:[{type:'pie', radius:['58%','84%'], label:{show:false}, stillShowZeroSum:false,
        emphasis:{scale:false}, itemStyle:{borderWidth:2,borderColor:colors.surface},
        data:components.map(row=>({name:row.label,value:Number(row.value)}))}],
    }));
  }
  const sunburst = chart('overview-sunburst', colors => ({
    animation:false, aria:{enabled:true}, color:colors.colors,
    tooltip:{...tooltip(colors), formatter:params => `${params.name}：${params.value} 人`},
    series:[{type:'sunburst', data:data.hierarchy.map(team=>{
      const color=colors.colors[teamIds.indexOf(team.id)%colors.colors.length];
      return {...team,itemStyle:{color},children:team.children.map(group=>({...group,
        itemStyle:{color:echarts.color.lift(color,.2)},children:group.children.map(leaf=>({...leaf,
          itemStyle:{color:echarts.color.lift(color,.4)}}))}))};
    }), radius:['22%','95%'], center:['50%','50%'],
      sort:null, nodeClick:'rootToNode', emphasis:{focus:'ancestor'},
      label:{fontSize:11, color:colors.ink, minAngle:24, rotate:'tangential', width:65, overflow:'truncate'},
      labelLayout:{hideOverlap:true},
      itemStyle:{borderWidth:2, borderColor:colors.surface},
      levels:[{}, {r0:'22%',r:'47%',label:{rotate:0,width:52}}, {r0:'47%',r:'71%'}, {r0:'71%',r:'95%'}]}],
  }));
  if (sunburst) {
    const detail = document.getElementById('sunburst-detail');
    sunburst.on('click', params => {detail.textContent = `${params.name} · ${params.value || 0} 人`;});
    document.getElementById('sunburst-reset').addEventListener('click', () => {
      sunburst.dispatchAction({type:'sunburstRootToNode', seriesIndex:0});
      detail.textContent = `已登记 ${data.total} 人`;
    });
  }

  for (const id of groupIds) {
    const option = document.createElement('option');
    option.value = id;
    const group = departments.get(id);
    option.textContent = `${group.team} / ${group.name}`;
    groupSelect.appendChild(option);
  }
  const detail = document.getElementById('network-detail');
  let visibleMembers = [];
  function describe(member) {
    const group = departments.get(member.department);
    detail.textContent = `${member.name} · ${group.team} / ${group.name}${member.position ? ' · '+member.position : ''}`;
  }
  const network = chart('overview-network', colors => {
    visibleMembers = data.members.filter(member => !groupSelect.value || member.department === groupSelect.value);
    const groups = [...new Set(visibleMembers.map(member => member.department))];
    const nodes = [], links = [];
    const clusters = groups.map(id=>({id,members:visibleMembers.filter(member=>member.department===id)}))
      .sort((a,b)=>b.members.length-a.members.length);
    clusters.forEach(cluster => {
      const {members} = cluster;
      members.forEach((member, index) => {
        nodes.push({...member, category:teamIds.indexOf(departments.get(cluster.id).team_id)});
        for (let previous=Math.max(0,index-3); previous<index; previous++) {
          links.push({source:members[previous].id, target:member.id, value:1/members.length});
        }
      });
    });
    detail.textContent = `${visibleMembers.length} 名在岗成员 · ${groups.length} 个业务组${data.unnamed && !groupSelect.value ? ` · ${data.unnamed} 人缺少明细` : ''}`;
    const container=document.getElementById('overview-network');
    const scale = Math.min(container.clientWidth,container.clientHeight)/360;
    return {animation:false, aria:{enabled:true}, color:colors.colors,
      tooltip:{...tooltip(colors), formatter:params => {
        if (params.dataType === 'edge') return '同一业务组';
        const group = departments.get(params.data.department);
        return `${params.name}\n${group.team} / ${group.name}\n${params.data.position || '岗位待补充'}`;
      }},
      series:[{type:'graph', layout:'force', left:24, right:24, top:24, bottom:24, data:nodes, links,
        force:{initLayout:'circular', repulsion:30*scale*scale, gravity:.25, edgeLength:groups.length===1 ? 90*scale : [28*scale,75*scale], friction:matchMedia('(prefers-reduced-motion: reduce)').matches ? .2 : .6,
          layoutAnimation:true},
        categories:teamIds.map(id=>({name:data.departments.find(group=>group.team_id===id).team})),
        roam:false, draggable:true, symbolSize:groups.length===1 ? 14 : 10,
        label:{show:groups.length===1 && nodes.length<=12,position:'right',color:colors.ink,fontSize:11},
        stateAnimation:{duration:0},
        emphasis:{focus:'none', scale:false, label:{show:groups.length===1 && nodes.length<=12},
          itemStyle:{borderColor:colors.ink,borderWidth:2}},
        lineStyle:{color:'source',opacity:.35,width:1}, itemStyle:{borderColor:colors.surface,borderWidth:1}}],
    };
  });
  if (network) {
    const redrawNetwork = charts[charts.length-1];
    groupSelect.addEventListener('change', redrawNetwork);
    document.getElementById('network-reset').addEventListener('click', redrawNetwork);
    network.on('click', params => {if (params.dataType === 'node') describe(params.data);});
  }

  const waterfallElement = document.getElementById('overview-waterfall-data');
  if (waterfallElement) {
    const rows = JSON.parse(waterfallElement.textContent).map(row => ({...row,
      start:Number(row.start),end:Number(row.end),value:Number(row.value)}));
    chart('overview-waterfall', colors => {
      const extent = Math.max(...rows.flatMap(row=>[Math.abs(row.start),Math.abs(row.end)]));
      const unit = extent >= 10000 ? 10000 : 1;
      return {animation:false, aria:{enabled:true},
        grid:{left:56,right:12,top:28,bottom:48,containLabel:false},
        tooltip:{...tooltip(colors), formatter:params => `${rows[params.dataIndex].label}\n${money.format(rows[params.dataIndex].value)} 元`},
        xAxis:{type:'category',data:rows.map(row=>row.label),axisTick:{show:false},axisLine:{lineStyle:{color:colors.line}},
          axisLabel:{color:colors.muted,fontSize:11,width:55,overflow:'truncate',interval:0}},
        yAxis:{type:'value',name:unit===10000?'万元':'元',nameTextStyle:{color:colors.muted,fontSize:11},
          splitNumber:3,axisLabel:{color:colors.muted,fontSize:11,formatter:value=>money.format(value/unit)},splitLine:{lineStyle:{color:colors.line}}},
        series:[{type:'custom',data:rows.map((row,index)=>[index,row.start,row.end]),
          encode:{x:0,y:[1,2]},renderItem:(params,api)=>{
            const row=rows[params.dataIndex], start=api.coord([api.value(0),api.value(1)]), end=api.coord([api.value(0),api.value(2)]);
            const width=Math.min(46,api.size([1,0])[0]*.6), color=row.total?colors.colors[0]:(row.value>=0?colors.colors[1]:colors.colors[2]);
            const children=[{type:'rect',shape:{x:start[0]-width/2,y:Math.min(start[1],end[1]),width,height:Math.max(1,Math.abs(start[1]-end[1]))},style:{fill:color}}];
            if (params.dataIndex<rows.length-1) children.push({type:'line',shape:{x1:end[0]+width/2,y1:end[1],x2:api.coord([api.value(0)+1,api.value(2)])[0]-width/2,y2:end[1]},style:{stroke:colors.line,lineWidth:1}});
            return {type:'group',children};
          }}],
      };
    });
  }
  new MutationObserver(() => charts.forEach(redraw=>redraw())).observe(document.documentElement, {attributes:true,attributeFilter:['data-palette','data-theme','class']});
})();
