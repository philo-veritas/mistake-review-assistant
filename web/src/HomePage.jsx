import React from "react";
import { ArrowRight, BarChart3, BookOpenCheck, Check, Layers3, Sparkles, WandSparkles } from "lucide-react";
import "./home.css";

const features = [
  { icon: BarChart3, index: "01", title: "看见整班学情", text: "从作业证据归纳高频错因与薄弱知识点，让下一次教学有据可循。" },
  { icon: Layers3, index: "02", title: "按需分层练习", text: "A、B、C 三层练习一次生成，教师逐题审核，学生拿到刚刚好的挑战。" },
  { icon: WandSparkles, index: "03", title: "把题目讲清楚", text: "题干、选项、解析与情境图保持完整，复杂题意也能回到清晰的纸面上。" },
];

function HomePage() {
  return <div className="home-page">
    <header className="home-nav">
      <a className="home-brand" href="/"><span className="home-brand-mark"><BookOpenCheck size={20} /></span><span><strong>错题分层作业</strong><small>学习证据 · 分层行动</small></span></a>
      <a className="home-nav-link" href="#how-it-works">怎么开始 <ArrowRight size={15} /></a>
    </header>

    <main>
      <section className="home-hero">
        <div className="home-hero-copy">
          <p className="home-kicker"><span />智能教学工作台</p>
          <h1>把每一道错题，<em>变成下一步。</em></h1>
          <p className="home-lede">从作业图片出发，读懂班级与个人的学习状态，生成可审核、可交付的分层练习。</p>
          <div className="home-actions"><a className="home-button home-button-primary" href="/teacher">进入教师端 <ArrowRight size={17} /></a><a className="home-button home-button-quiet" href="/student">进入学生端 <ArrowRight size={17} /></a></div>
          <div className="home-trust"><span><Check size={14} />教师审核后再交付</span><span><Check size={14} />学生作业独立保存</span></div>
        </div>
        <div className="home-hero-art" aria-label="分层练习示意">
          <div className="home-art-caption"><span>WORKSHEET / 01</span><span>READY TO REVIEW</span></div>
          <div className="home-paper">
            <div className="home-paper-top"><span>六年级 · 数学</span><b>分数单元</b><span>2026.09</span></div>
            <div className="home-paper-title">本次作业学情切片</div>
            <div className="home-paper-rule" />
            <div className="home-paper-row"><span>正确率</span><strong>71%</strong><i className="home-bar"><b style={{ width: "71%" }} /></i></div>
            <div className="home-paper-row"><span>高频薄弱点</span><strong>03</strong><i className="home-bar coral"><b style={{ width: "48%" }} /></i></div>
            <div className="home-paper-note"><Sparkles size={15} /><span>建议：先约分，再计算</span></div>
            <div className="home-paper-grid"><div><small>A</small><b>学有余力</b><span>拓展挑战</span></div><div><small>B</small><b>中等水平</b><span>巩固提升</span></div><div><small>C</small><b>基础薄弱</b><span>基础巩固</span></div></div>
          </div>
          <div className="home-float home-float-top"><span className="home-float-dot" />03 层级练习已生成</div>
          <div className="home-float home-float-bottom"><BarChart3 size={16} /><span>审核进度 <b>08 / 12</b></span></div>
        </div>
      </section>

      <section className="home-marquee"><span>ANALYZE</span><i>·</i><span>REVIEW</span><i>·</i><span>DIFFERENTIATE</span><i>·</i><span>DELIVER</span></section>

      <section className="home-features" id="how-it-works">
        <div className="home-section-intro"><p className="home-kicker"><span />一套完整的教学动作</p><h2>从“知道错了”<br /><em>走到“知道怎么练”。</em></h2></div>
        <div className="home-feature-list">{features.map(({ icon: Icon, index, title, text }) => <article className="home-feature" key={index}><div className="home-feature-head"><span>{index}</span><Icon size={20} /></div><h3>{title}</h3><p>{text}</p></article>)}</div>
      </section>

      <section className="home-roles"><div className="home-role home-role-teacher"><div><p className="home-role-label">FOR TEACHERS</p><h2>教师端</h2><p>上传一组作业，得到一份可以逐题确认的班级分析与分层练习。</p><a href="/teacher">进入教师工作台 <ArrowRight size={16} /></a></div><div className="home-role-number">01</div></div><div className="home-role home-role-student"><div><p className="home-role-label">FOR STUDENTS</p><h2>学生端</h2><p>上传自己的作业，看到错因、建议和适合自己的下一组练习。</p><a href="/student">进入学生作业本 <ArrowRight size={16} /></a></div><div className="home-role-number">02</div></div></section>
    </main>
    <footer className="home-footer"><span>错题分层作业</span><span>让学习证据，抵达下一次行动。</span></footer>
  </div>;
}

export default HomePage;
