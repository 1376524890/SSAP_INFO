// Only used by Playwright to exercise the published dashboard contract.
module.exports = function wallResponse(url) {
  const week = url.searchParams.get('board') === 'week'
  const topics = [{id:'study',label:'自习室开放时间'}, {id:'event',label:'讲座报名'}]
  const picked = topics.find(t => t.id === url.searchParams.get('topic')) || topics[0]
  const series = {label:picked.label, color:'#235ec7', values:[6,8,10,12]}
  const updatedAt = '2026-12-10T06:30:00Z'
  return {status:'published',latestObservation:null,data:{
    updatedAt,scope:'全校榜单',topics,boards:[],notice:'',
    labels:week ? ['周一','周二','周三','周四'] : ['09:00','11:00','13:00','14:30'],
    trend:[series],summary:'议题研判依据见榜单记录。',
    keywords: ['自习室','讲座','公告','预约','时间','活动','图书馆','校历'].map((label,i) =>
      ({label,topicId:topics[i%2].id,weight:4-i%4,tone:i%3})),
    composition:topics.map(t=>({...t,count:6,color:series.color})),
    detail:{topicId:picked.id,title:picked.label,boardLabel:'校园榜单',
      ranks:[{...series,values:[10,null,8,null]}],analysis:'从第 10 名升至第 8 名，最后一个时点未上报。',
      evidence:[{id:'1',time:updatedAt,board:'校园榜单',display:'未上报'}]},
  }}
}
