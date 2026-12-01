"""Procedurally generated, bilingual Hong Kong passenger profiles.

English given names and Chinese given names are paired identities, not
transliterations. Dialogue never specifies a route, time, or belongings that
the game would need to track.
"""

from dataclasses import dataclass
import random


@dataclass(frozen=True)
class PassengerTraits:
    luggage: int = 0
    bag: str = ""
    animal: str = ""
    wheelchair: bool = False

    @classmethod
    def generate(cls, rng: random.Random) -> "PassengerTraits":
        luggage_roll = rng.random()
        luggage = 2 if luggage_roll < 0.01 else 1 if luggage_roll < 0.06 else 0
        bag_roll, animal_roll = rng.random(), rng.random()
        return cls(
            luggage,
            "handbag" if bag_roll < 0.2 else "backpack" if bag_roll < 0.4 else "",
            (
                rng.choice(("dog", "cat"))
                if animal_roll < 0.05
                else "bird" if animal_roll < 0.07 else ""
            ),
            rng.random() < 0.03,
        )

    def data(self) -> dict:
        return {
            "luggage": self.luggage,
            "bag": self.bag,
            "animal": self.animal,
            "wheelchair": self.wheelchair,
        }

    def charges(self, source: str) -> dict:
        return {
            "luggage": self.luggage * 6,
            "animal": 5 if self.animal else 0,
            "booking": 5 if source == "phone" else 0,
        }


_SURNAMES = (
    ("Chan", "陳"), ("Wong", "黃"), ("Lee", "李"), ("Cheung", "張"),
    ("Lau", "劉"), ("Lam", "林"), ("Leung", "梁"), ("Ho", "何"),
    ("Ng", "吳"), ("Chung", "鍾"), ("Cheng", "鄭"), ("Kwan", "關"),
    ("Chau", "周"), ("Tang", "鄧"), ("Fung", "馮"), ("Yip", "葉"),
    ("Luk", "陸"), ("Tsang", "曾"), ("Lo", "盧"), ("Choi", "蔡"),
    ("Tam", "譚"), ("Mak", "麥"), ("Yuen", "袁"), ("Tong", "唐"),
    ("Poon", "潘"), ("Ko", "高"), ("Lai", "黎"), ("Tse", "謝"),
    ("Kwok", "郭"), ("Au", "歐"), ("So", "蘇"), ("Fong", "方"),
    ("Ip", "葉"), ("Shum", "沈"), ("Wan", "溫"), ("Sit", "薛"),
    ("Yau", "邱"), ("Hung", "洪"), ("Wai", "韋"), ("Man", "文"),
)

_GIVEN_NAMES = (
    ("Alex", "嘉樂"), ("Amy", "嘉欣"), ("Angela", "穎欣"),
    ("Anita", "雅婷"), ("Ben", "志明"), ("Bonnie", "慧珊"),
    ("Brian", "家俊"), ("Carmen", "詠琪"), ("Cathy", "佩珊"),
    ("Charles", "志豪"), ("Chloe", "曉彤"), ("Chris", "子軒"),
    ("Clara", "嘉怡"), ("Daniel", "文傑"), ("David", "浩然"),
    ("Derek", "俊賢"), ("Edith", "淑儀"), ("Edward", "偉倫"),
    ("Elaine", "美玲"), ("Ella", "芷晴"), ("Eric", "俊傑"),
    ("Esther", "詠恩"), ("Eunice", "穎怡"), ("Felix", "柏軒"),
    ("Fiona", "曉晴"), ("Francis", "志強"), ("Grace", "雅雯"),
    ("Helen", "美華"), ("Henry", "家豪"), ("Iris", "芷欣"),
    ("Ivan", "子健"), ("Jackie", "嘉文"), ("Janet", "秀蘭"),
    ("Jason", "俊朗"), ("Jennifer", "慧敏"), ("Jessica", "嘉琪"),
    ("Joanne", "婉君"), ("Jordan", "子朗"), ("Joyce", "佩儀"),
    ("Karen", "慧琳"), ("Kenny", "建宏"), ("Kevin", "偉傑"),
    ("Kitty", "嘉敏"), ("Leo", "浩軒"), ("Linda", "麗娟"),
    ("Maggie", "美琪"), ("Mandy", "曼婷"), ("Martin", "文浩"),
    ("May", "美欣"), ("Michael", "志偉"), ("Michelle", "曉雯"),
    ("Natalie", "詠欣"), ("Nick", "家誠"), ("Olivia", "芷柔"),
    ("Patrick", "柏賢"), ("Rachel", "雅欣"), ("Raymond", "偉明"),
    ("Rita", "麗珊"), ("Sam", "子謙"), ("Sandy", "慧婷"),
    ("Simon", "嘉豪"), ("Sophie", "穎珊"), ("Stephanie", "詠晴"),
    ("Stephen", "俊豪"), ("Tina", "美婷"), ("Tony", "志文"),
    ("Vincent", "文軒"), ("Vivian", "嘉慧"), ("Wendy", "慧君"),
    ("William", "家明"), ("Yvonne", "婉儀"), ("Zoe", "芷琪"),
)

# Role and its pickup/arrival lines are selected together.
_SCENARIOS = (
    ("Market regular", "街市熟客", "I enjoy browsing the stalls at the market.", "我鍾意行街市，睇下各個檔口。", "There's always something interesting at the market.", "街市成日都有啲有趣嘢睇。"),
    ("Tea enthusiast", "飲茶愛好者", "A pot of good tea can really make my day.", "一壺好茶真係令人心情好啲。", "I'll be thinking about which tea to try next.", "我要諗下下次試咩茶先。"),
    ("Restaurant cook", "餐廳廚師", "I've been thinking about a new dish.", "我最近諗緊一道新菜式。", "Perhaps I'll try that recipe soon.", "或者我遲啲試下嗰個食譜。"),
    ("Baker", "麵包師", "The smell of fresh bread is hard to beat.", "新鮮麵包嘅香味真係好吸引。", "I might try a different recipe next time.", "下次我可能會試下另一個食譜。"),
    ("Barista", "咖啡師", "I'm always curious about different coffee beans.", "我成日都想試下唔同嘅咖啡豆。", "There's always another coffee to discover.", "總有新咖啡等住我去發掘。"),
    ("Cha chaan teng server", "茶餐廳侍應", "A good milk tea takes practice.", "沖杯好奶茶都要練習㗎。", "I could talk about milk tea all day.", "講奶茶我可以講足一日。"),
    ("Florist", "花店店員", "I love seeing the flowers change with the seasons.", "我好鍾意睇四季唔同嘅花。", "There's always a new colour combination to try.", "總有新嘅顏色配搭可以試。"),
    ("Bookshop worker", "書店店員", "I keep discovering books I want to read.", "我成日發現有新書想睇。", "My reading list keeps getting longer.", "我想睇嘅書越嚟越多喇。"),
    ("Librarian", "圖書館館員", "It's lovely when someone finds the right book.", "見到人搵到啱睇嘅書，感覺真好。", "There's always another story to explore.", "總有另一個故事等住人去探索。"),
    ("Teacher", "老師", "There's always something new to learn.", "總有新嘢可以學。", "Learning never really stops, does it?", "學習真係永無止境，係咪？"),
    ("University student", "大學生", "I've been exploring subjects outside my course.", "我最近睇緊本科以外嘅學問。", "There's so much more to learn.", "仲有好多嘢要學。"),
    ("Nurse", "護士", "A little kindness can make a difficult day easier.", "少少關心都可以令辛苦嘅一日好過啲。", "It's good to look after each other.", "大家互相關心真係好重要。"),
    ("Pharmacist", "藥劑師", "I appreciate it when people feel comfortable asking questions.", "有人放心問問題，我都好開心。", "Clear explanations can make a real difference.", "解釋清楚真係好重要。"),
    ("Physiotherapist", "物理治療師", "Small steps can make a big difference over time.", "慢慢嚟，細小進步都可以累積成大改變。", "Patience and practice go a long way.", "耐心同練習都好重要。"),
    ("Social worker", "社工", "Listening carefully is an important part of my work.", "用心聆聽係我工作好重要嘅一部分。", "Everyone deserves to be heard.", "每個人都值得被聆聽。"),
    ("Community volunteer", "社區義工", "I enjoy meeting people in the neighbourhood.", "我好鍾意認識社區入面嘅人。", "Little acts of kindness add up.", "細小嘅善意都可以累積起嚟。"),
    ("Architect", "建築師", "I enjoy noticing the details in buildings around town.", "我鍾意留意街上建築物嘅細節。", "There's always another interesting facade to notice.", "總有另一個有趣嘅建築外牆可以留意。"),
    ("Urban planner", "城市規劃師", "I'm interested in how public spaces bring people together.", "我好關心公共空間點樣令大家聚埋一齊。", "Good public spaces matter to a neighbourhood.", "好嘅公共空間對社區好重要。"),
    ("Engineer", "工程師", "I enjoy figuring out how things work.", "我好鍾意研究啲嘢點樣運作。", "There's always a new problem to solve.", "總有新問題等住解決。"),
    ("Electrician", "電工", "Careful work makes all the difference.", "做嘢細心真係好重要。", "It's satisfying when a job is done well.", "做好一份工作真係好有滿足感。"),
    ("Mechanic", "汽車維修技工", "I like the challenge of finding what needs fixing.", "我鍾意搵出問題所在嘅挑戰。", "A well-maintained vehicle makes a difference.", "車輛保養得好真係有分別。"),
    ("Software developer", "軟件開發員", "I enjoy finding simple solutions to tricky problems.", "我鍾意用簡單方法解決棘手問題。", "Sometimes the simplest idea works best.", "有時最簡單嘅方法反而最好。"),
    ("Designer", "設計師", "I find inspiration in everyday details.", "我會喺日常生活嘅細節搵靈感。", "Ideas can come from unexpected places.", "靈感可以喺意想不到嘅地方出現。"),
    ("Illustrator", "插畫師", "I like sketching the little details of city life.", "我鍾意畫低城市生活嘅小細節。", "There are so many things worth drawing.", "有好多嘢都值得畫低。"),
    ("Photographer", "攝影師", "The city looks different from every angle.", "城市由唔同角度睇都有唔同風景。", "There's always another perspective to find.", "總有另一個角度可以發掘。"),
    ("Musician", "音樂人", "I've had a melody in my head lately.", "我最近腦海入面成日有段旋律。", "I wonder where that melody will lead.", "唔知嗰段旋律最後會變成點呢。"),
    ("Music teacher", "音樂老師", "It's wonderful to hear someone find their rhythm.", "聽到人搵到自己嘅節奏真係好開心。", "Practice can be enjoyable too.", "練習都可以好開心㗎。"),
    ("Dancer", "舞者", "I love how movement can tell a story.", "我好鍾意用動作講故事。", "There's always a new movement to explore.", "總有新動作可以探索。"),
    ("Actor", "演員", "I enjoy discovering what makes a character tick.", "我鍾意摸索角色嘅想法。", "Every character has a story.", "每個角色都有自己嘅故事。"),
    ("Stage technician", "舞台技術員", "A lot of teamwork goes into a performance.", "一場演出背後需要好多團隊合作。", "It's great when everyone works together.", "大家合作無間真係好。"),
    ("Journalist", "記者", "Good stories start with listening.", "好故事由聆聽開始。", "There are so many perspectives to learn from.", "有好多唔同角度值得了解。"),
    ("Translator", "翻譯員", "Finding just the right words can be a puzzle.", "搵到最貼切嘅字眼有時真係要花心思。", "Language always has more to teach us.", "語言總有更多嘢值得學。"),
    ("Accountant", "會計師", "I find it satisfying when the numbers all add up.", "啲數目對得啱真係好有滿足感。", "A little attention to detail goes a long way.", "留意細節真係好重要。"),
    ("Office administrator", "辦公室行政人員", "I enjoy making things run a little more smoothly.", "我鍾意令事情進行得順暢啲。", "Being organised really helps.", "做事有條理真係有幫助。"),
    ("Shopkeeper", "店主", "I enjoy chatting with people in the neighbourhood.", "我鍾意同街坊傾下偈。", "It's nice getting to know the community.", "認識社區嘅人真係好。"),
    ("Tailor", "裁縫", "A good fit can make all the difference.", "衫褲合身真係好重要。", "The details are worth taking time over.", "細節值得花時間做好。"),
    ("Hairdresser", "髮型師", "A fresh look can give someone a boost.", "轉個新髮型可以令人精神啲。", "It's lovely helping people feel their best.", "幫人搵到最滿意嘅造型真係開心。"),
    ("Gardener", "園藝工作者", "Plants have a way of teaching you patience.", "種植物真係可以訓練耐性。", "It's rewarding to see things grow.", "見住植物成長真係好有滿足感。"),
    ("Conservation worker", "自然保育工作者", "Hong Kong has some wonderful green spaces.", "香港有好多好靚嘅綠色空間。", "It's worth looking after our natural spaces.", "我哋嘅自然環境值得好好愛護。"),
    ("Hiking enthusiast", "行山愛好者", "I love discovering Hong Kong's walking trails.", "我好鍾意發掘香港嘅行山路線。", "There's always another trail to explore.", "總有另一條路線等住探索。"),
    ("Swimmer", "游泳愛好者", "I enjoy the steady rhythm of swimming.", "我好鍾意游水時嗰種穩定嘅節奏。", "Swimming is a good way to clear my head.", "游水係一個整理思緒嘅好方法。"),
    ("Badminton player", "羽毛球愛好者", "A friendly game of badminton is always fun.", "同朋友打場羽毛球總係好開心。", "I'm looking forward to another game sometime.", "期待遲啲再打一場。"),
    ("Chess player", "棋藝愛好者", "I enjoy thinking through a good chess position.", "我鍾意慢慢研究棋局。", "There's always another move to consider.", "總有另一着棋可以考慮。"),
    ("Film enthusiast", "電影愛好者", "I love talking about Hong Kong films.", "我好鍾意傾香港電影。", "There's always another film to discover.", "總有另一套電影等住發掘。"),
    ("History enthusiast", "歷史愛好者", "The city's old streets have fascinating stories.", "香港嘅舊街道有好多精彩故事。", "There's so much local history to explore.", "本地歷史有好多值得探索嘅地方。"),
    ("Museum guide", "博物館導賞員", "I enjoy sharing stories behind the exhibits.", "我鍾意同人分享展品背後嘅故事。", "There's always more to discover in an exhibit.", "每件展品總有更多值得發掘嘅地方。"),
    ("Craftsperson", "手作工藝師", "I like making things carefully by hand.", "我鍾意親手細心製作嘢。", "It's satisfying to see an idea take shape.", "見到一個想法慢慢成形真係好滿足。"),
    ("Potter", "陶藝師", "Working with clay takes patience.", "做陶藝要有耐性。", "Every piece turns out a little differently.", "每件作品做出嚟都會有少少唔同。"),
    ("Calligraphy enthusiast", "書法愛好者", "I enjoy practising brush strokes.", "我鍾意練習寫毛筆字。", "There's always room to improve a stroke.", "每一筆都有進步空間。"),
    ("Language learner", "語言學習者", "I enjoy picking up new expressions.", "我鍾意學新嘅表達方式。", "There's always another phrase to learn.", "總有新詞句可以學。"),
    ("Retiree", "退休人士", "I enjoy having time to explore my interests.", "有時間發掘自己嘅興趣，我好開心。", "It's nice to keep learning new things.", "繼續學新嘢真係好。"),
    ("Parent", "家長", "Family routines can change so quickly.", "家庭日常嘅安排可以變得好快。", "It's good to appreciate the little moments.", "珍惜日常小時刻真係好。"),
    ("Neighbourhood organiser", "社區活動籌辦人", "I enjoy bringing neighbours together.", "我鍾意令街坊聚埋一齊。", "A strong community starts with getting to know each other.", "大家互相認識，社區就更有凝聚力。"),
    ("Cycling enthusiast", "單車愛好者", "I enjoy exploring the city on two wheels.", "我鍾意踩單車探索城市。", "It's nice to see familiar places differently.", "用另一個角度睇熟悉嘅地方真係好。"),
    ("Ferry enthusiast", "渡輪愛好者", "I love watching the ferries cross the harbour.", "我好鍾意睇渡輪橫過維港。", "The harbour is always interesting to watch.", "維港嘅景色總係好睇。"),
    ("Tram enthusiast", "電車愛好者", "I enjoy the sound of the trams around town.", "我好鍾意聽街上電車嘅聲音。", "The trams are part of the city's character.", "電車係香港特色嘅一部分。"),
    ("Radio presenter", "電台主持", "I enjoy hearing people's different stories.", "我鍾意聽唔同人嘅故事。", "A good conversation can brighten the day.", "一段好對話可以令一日開心啲。"),
    ("Researcher", "研究員", "A good question can lead in unexpected directions.", "一個好問題可以帶嚟意想不到嘅發現。", "Curiosity keeps things interesting.", "有好奇心，事情就會有趣啲。"),
    ("Fitness instructor", "健身教練", "Everyone has their own pace when it comes to exercise.", "做運動每個人都有自己嘅節奏。", "Finding a routine you enjoy makes a difference.", "搵到自己鍾意嘅運動習慣好重要。"),
    ("Dog trainer", "狗隻訓練員", "Patience is important when working with dogs.", "訓練狗隻嘅時候耐性好重要。", "Every dog learns at its own pace.", "每隻狗學習嘅步伐都唔同。"),
)

_PICKUP_EXTRAS = (
    ("Thanks for stopping.", "唔該你停車。"),
    ("Hello, and thanks for the ride.", "你好，唔該你車我。"),
    ("Glad to get a ride.", "有車搭就好喇。"),
    ("Thanks, I appreciate it.", "唔該晒，多謝你。"),
    ("Hello! Nice to meet you.", "你好！好高興認識你。"),
    ("Thanks for picking me up.", "唔該你接我。"),
    ("It's nice to sit down for a bit.", "可以坐低一陣真係好。"),
    ("Hope your day is going well.", "希望你今日一切順利。"),
    ("I enjoy watching the city go by.", "我鍾意睇沿途嘅城市風景。"),
    ("There's always something happening around town.", "城中總有唔同事情發生。"),
    ("It's good to have a moment to relax.", "有一刻可以放鬆下真係好。"),
    ("Thanks for your help.", "唔該晒你幫手。"),
)

_ARRIVAL_EXTRAS = (
    ("Thanks for the ride!", "唔該晒你車我！"),
    ("Thank you, take care!", "多謝你，保重！"),
    ("Much appreciated. See you!", "唔該晒，再見！"),
    ("Thanks, and all the best!", "多謝，祝你一切順利！"),
    ("That was a pleasant ride, thank you.", "搭車好舒服，多謝你。"),
    ("Thanks for your help. Bye!", "多謝你幫手，再見！"),
    ("It's been nice chatting. Take care!", "傾得好開心，保重！"),
    ("Thank you. Have a good day!", "多謝你，祝你今日愉快！"),
    ("I appreciate the ride. Goodbye!", "唔該你車我，再見！"),
    ("Thanks again, and take care on the road.", "再次多謝你，揸車小心。"),
    ("Lovely to meet you. Thanks!", "好高興認識你，多謝！"),
    ("Thanks! See you around.", "唔該晒！有緣再見。"),
)


def generate_passenger(rng: random.Random) -> dict[str, str]:
    """Return one profile; the supplied RNG controls every random choice."""
    surname, surname_zh = rng.choice(_SURNAMES)
    given, given_zh = rng.choice(_GIVEN_NAMES)
    role, role_zh, pickup, pickup_zh, arrival, arrival_zh = rng.choice(_SCENARIOS)
    pickup_extra, pickup_extra_zh = rng.choice(_PICKUP_EXTRAS)
    arrival_extra, arrival_extra_zh = rng.choice(_ARRIVAL_EXTRAS)
    return {
        "name": f"{given} {surname}",
        "zh": f"{surname_zh}{given_zh}",
        "role": role,
        "role_zh": role_zh,
        "pickup": f"{pickup} {pickup_extra}",
        "pickup_zh": f"{pickup_zh}{pickup_extra_zh}",
        "arrival": f"{arrival} {arrival_extra}",
        "arrival_zh": f"{arrival_zh}{arrival_extra_zh}",
    }
