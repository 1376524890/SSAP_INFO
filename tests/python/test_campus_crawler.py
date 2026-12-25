"""Recognizing the main content of a collected page: marked bodies, custom templates, directories."""
import unittest

import campus.crawler as crawler

ROOT = 'https://ie.cufe.edu.cn/'


def frame(main, title, links=30):
    """A page of a campus site: header, menu, side column, trail, main area and footer."""
    menu = ''.join(f'<li><a href="/menu{i}.htm">栏目菜单{i}</a></li>' for i in range(links))
    return f'''<!DOCTYPE html><html><head><meta charset="utf-8"><title>{title}</title></head><body>
<div class="g-head"><a href="/index.htm"><img src="/logo.png" alt="信息学院"></a><a href="/guide.pdf">培养方案</a>
<a href="https://www.cufe.edu.cn/">学校主页</a><ul>{menu}</ul></div>
<div class="g-nav-wrap">{menu}</div>
<div class="list-wrap"><div class="s-left"><div class="sTit"><h2>学院概况</h2></div>
<div class="ltMenu"><ul><li><a href="/xygk/xyjj.htm">学院简介</a></li></ul></div></div>
<div class="s-right"><div class="rTit">当前位置: <a href="/index.htm">网站首页</a><span>&gt;</span>
<a href="/xygk/xyjj.htm">学院概况</a></div>
<div class="subMain">{main}</div></div></div>
<div class="g-foot"><p>版权所有© 中央财经大学信息学院</p><p>学院南路校区地址：北京市海淀区学院南路39号 邮编：100081</p></div>
</body></html>'''.encode()


def read(main, title, url=ROOT + 'xygk/xyjj.htm'):
    return crawler.extract(frame(main, title), url, ROOT)


PROSE = ('<p class="vsbcontent_start">信息学院的前身是组建于1987年的经济信息管理系，1996年更名为信息管理系。</p>'
         '<p>2004年，设立经济信息管理博士点，<strong>在信息管理系的基础上成立信息学院</strong>，成为学校唯一的工科一级学科。</p>')
HEADING = '<h2 class="g-lm-title"><span class="g-actborder">学院简介</span></h2>'


class MarkedBodies(unittest.TestCase):
    def test_body_inside_a_vote_form_is_kept(self):
        # VSB wraps a news article in its vote form; dropping the form dropped the article with it.
        main = ('<div class="show"><h2 align="center">党员大会顺利召开</h2>'
                '<p class="sTime"><span>发布时间 ：2026年06月02日</span><span>来源 ：学院办公室</span></p>'
                '<form name="vote" action="/vote.htm" method="post"><input type="hidden" name="id" value="1">'
                f'<div id="vsb_content_4" class="con"><div class="v_news_content">{PROSE}</div></div>'
                '<button type="submit">投票</button></form>'
                '<div class="sBot"><ul><li><b>上一页：</b><a href="/info/1055/7596.htm">上一条新闻的标题</a></li>'
                '<li><b>下一篇新闻：</b><a href="/info/1055/7573.htm">下一条新闻的标题</a></li></ul></div></div>')
        links, title, text, issued = read(main, '党员大会顺利召开-信息学院-中央财经大学信息学院')
        self.assertEqual(title, '党员大会顺利召开')
        self.assertEqual(issued, '2026-06-02')
        self.assertIn('在信息管理系的基础上成立信息学院，成为学校唯一的工科一级学科。', text)
        for stray in ('投票', '上一页', '来源', '版权所有', '栏目菜单'):
            self.assertNotIn(stray, text)
        # Links inside the form are followed like any other.
        self.assertIn(ROOT + 'info/1055/7596.htm', links)
        self.assertIn(ROOT + 'info/1055/7573.htm', links)

    def test_numbered_vsb_body(self):
        # VSB numbers the id of a static page's body: vsb_content_4_1091 around vsb_content_4.
        main = (f'{HEADING}<div class="show"><p><div id="vsb_content_4_1091_u91">'
                f'<div id="vsb_content_4">{PROSE}</div></div></p></div>')
        links, title, text, issued = read(main, '学院简介-信息学院-中央财经大学信息学院')
        self.assertEqual(title, '学院简介')
        self.assertEqual(issued, None)
        self.assertTrue(text.startswith('信息学院的前身是组建于1987年的经济信息管理系'))

    def test_empty_body_and_blog_index_are_not_articles(self):
        empty = '<div id="vsb_content_4" class="con"><img src="/__local/poster.png"></div>'
        self.assertEqual(read(empty, '学术预告-信息学院')[1:], ('', '', None))
        posts = ''.join(f'<article><h2>文章{i}</h2><p>{PROSE}</p></article>' for i in range(3))
        self.assertEqual(read(posts, '博客-信息学院')[1:], ('', '', None))

    def test_table_keeps_its_rows(self):
        rows = ''.join(f'<tr><td>国家重点研发计划项目{i}</td><td>2023-12-0{i}</td><td>章宁</td></tr>' for i in range(1, 5))
        _, _, text, _ = read(f'<div id="vsb_content_2_6271_u91"><table>{rows}</table></div>', '科研项目-信息学院')
        self.assertEqual(text.splitlines()[0], '国家重点研发计划项目1 | 2023-12-01 | 章宁')

    def test_inline_text_stays_one_sentence_and_keeps_its_spaces(self):
        body = ('<p>The <b>School of Information</b> was <a href="/history.htm">founded</a> in 1987, with 12 staff.</p>'
                '<p>It teaches \u200beconomics and information management\u200b to 596 students on two campuses.</p>')
        _, _, text, _ = read(f'<div class="v_news_content">{body}</div>', 'Introduction')
        self.assertEqual(text, 'The School of Information was founded in 1987, with 12 staff.\n'
                               'It teaches economics and information management to 596 students on two campuses.')


class UnmarkedBodies(unittest.TestCase):
    def test_custom_template_with_more_menu_links_than_paragraphs(self):
        # No marked body: the main area is found by where the page's own text is, not by counting links.
        main = f'{HEADING}<div class="show"><div class="text">{PROSE}</div></div>'
        links, title, text, issued = read(main, '学院简介-信息学院-中央财经大学信息学院')
        self.assertEqual((title, issued), ('学院简介', None))
        self.assertEqual(text, '信息学院的前身是组建于1987年的经济信息管理系，1996年更名为信息管理系。\n'
                               '2004年，设立经济信息管理博士点，在信息管理系的基础上成立信息学院，成为学校唯一的工科一级学科。')
        self.assertIn(ROOT + 'menu0.htm', links)   # the frame's links are still followed
        self.assertNotIn(ROOT + 'guide.pdf', links)   # files are not pages
        self.assertNotIn('https://www.cufe.edu.cn/', links)   # nor is anything outside the directory

    def test_short_policy_terms_survive_beside_the_dominant_paragraph(self):
        long = '申请人须在教务系统填写表单并提交材料，由学院核实申请信息后通知结果。' * 5
        main = (f'{HEADING}<div class="show"><div><p>{long}</p></div>'
                '<section><p>交换生除外。</p><p>截止：12月20日。</p></section>'
                '<div class="sidebar"><p>这是侧栏公告。</p></div></div>')
        _, title, text, _ = read(main, '学院简介-信息学院')
        self.assertEqual(title, '学院简介')
        self.assertEqual(text.splitlines(), [long, '交换生除外。', '截止：12月20日。'])

    def test_roles_above_names_are_an_article(self):
        def person(role, name, number):
            return (f'<div class="xrld2"><h3>{role}</h3><div class="xrld3"><ul style="display:flex;">'
                    f'<li><a href="../info/1387/{number}.htm"><span>{name}</span></a></li></ul></div></div>')
        main = ('<h2 class="g-lm-title"><span class="g-actborder">学院领导</span></h2><div class="xrld-left">'
                + person('院长', '章 宁', 6200) + person('党委书记', '方德风', 3958) + person('副院长', '王熙', 6859) + '</div>')
        _, title, text, _ = read(main, '学院领导-信息学院-中央财经大学信息学院')
        self.assertEqual(title, '学院领导')
        self.assertEqual(text.splitlines(), ['院长', '章 宁', '党委书记', '方德风', '副院长', '王熙'])

    def test_directories_stay_directories(self):
        def column(items):
            return ''.join(f'<li><a href="/info/1066/{7000 + i}.htm">{item}</a>'
                           f'<span class="date">2026-12-{i + 1:02d}</span></li>'
                           for i, item in enumerate(items))
        titles = [f'我院学子在第十二届{i}全国大学生竞赛中荣获佳绩' for i in range(12)]
        news = (f'<h2 class="g-lm-title"><span class="g-actborder">学院新闻</span></h2>'
                f'<ul class="news-list">{column(titles)}</ul>')
        links, _, text, _ = read(news, '学院新闻-信息学院-中央财经大学信息学院', ROOT + 'xyxw.htm')
        self.assertEqual(text, '')
        self.assertIn(ROOT + 'info/1066/7000.htm', links)   # the listed articles are still collected
        # A roster that is only names, a topic page with a title above one link, a page of counts.
        roster = '<h2 class="g-lm-title"><span>教授</span></h2><ul><li><a href="/info/1387/6224.htm">朱建明</a></li></ul>'
        self.assertEqual(read(roster, '教授-信息学院')[1:], ('', '', None))
        topic = (HEADING + '<ul><li><a href="/info/1626/7792.htm">党委召开党支部书记工作例会 2026年12月07日</a></li></ul>'
                 '<div class="pb_pages"><span>首页</span><span>上页</span><span>1</span><span>下页</span><span>尾页</span>'
                 '<span>共1页</span><span>到第</span><input id="u9_goto"><span>页</span><a href="javascript:;">跳转</a></div>')
        self.assertEqual(read(topic, '学院简介-信息学院')[1:], ('', '', None))
        portal = ''.join(f'<div class="main"><h2>学院新闻<span>NEWS</span><a href="/xyxw.htm">+更多</a></h2>'
                         f'<ul>{column(titles)}</ul></div>' for _ in range(4))
        self.assertEqual(read(portal, '信息学院-中央财经大学信息学院', ROOT)[1:], ('', '', None))

    def test_the_pages_heading_beats_the_sites_name_in_the_masthead(self):
        main = '<main><h1>培养方案</h1><p>' + PROSE + '</p></main><aside><h2>相关链接</h2><p>旧版培养方案请到教务处档案室查询纸质文件</p></aside>'
        body = (f'<html><head><title>培养方案-教务处</title></head><body><header><h1>教务处</h1></header>'
                f'{main}</body></html>').encode()
        _, title, text, _ = crawler.extract(body, ROOT + 'plan.htm', ROOT)
        self.assertEqual(title, '培养方案')
        self.assertTrue(text.startswith('信息学院的前身'), text)

    def test_footer_and_masthead_do_not_leak_into_the_page(self):
        body = (f'<html><head><title>学院简介-某大学</title></head><body><header><h1>某大学信息学院</h1></header>'
                f'<div class="wrap"><h2>学院简介</h2><div class="text">{PROSE}</div></div>'
                '<footer><a href="/about.htm">关于我们</a><p>版权所有 © 某大学信息学院 地址：学院南路39号</p></footer>'
                '</body></html>').encode()
        links, title, text, _ = crawler.extract(body, ROOT + 'xygk/xyjj.htm', ROOT)
        self.assertEqual(title, '学院简介')
        self.assertNotIn(ROOT + 'about.htm', links)
        for stray in ('版权所有', '某大学信息学院', '学院南路'):
            self.assertNotIn(stray, text)

    def test_too_short_and_binary_pages(self):
        brief = f'{HEADING}<div class="show"><p>电话：010-61776597</p></div>'
        self.assertEqual(read(brief, '学院简介-信息学院')[1:], ('', '', None))
        with self.assertRaises(ValueError):
            crawler.extract(b'<html><body><p>\x00</p></body></html>', ROOT + 'a.htm', ROOT)


if __name__ == '__main__':
    unittest.main()
