import Icon from './Icon.jsx'

const STEPS = ['抽题', '备课', '试讲', '报告']

// 流程位置指示器。替代各页面各写一句「第二步 · 计时备课」的做法：
// 位置由图形表达，不占正文。
export default function FlowSteps({ active }) {
  return (
    <ol className="flow-steps" aria-label="练习流程">
      {STEPS.map((label, index) => (
        <li
          key={label}
          className={index === active ? 'is-on' : index < active ? 'is-done' : ''}
          aria-current={index === active ? 'step' : undefined}
        >
          <i>{index < active ? <Icon name="check" size={12} /> : index + 1}</i>
          <span>{label}</span>
        </li>
      ))}
    </ol>
  )
}
