"""Words that help to recognize people in free text.

The lists are deliberately plain data. They cover common names of many countries, not
all of them: a name that is missing here is found only through a field, a known person
or the words around it.
"""

from __future__ import annotations

import unicodedata


def fold(word: str) -> str:
    """Lower case without accents, so 'Kovács' and 'KOVACS' are the same."""
    plain = unicodedata.normalize("NFKD", word.replace("ł", "l").replace("Ł", "L"))
    return "".join(char for char in plain if not unicodedata.combining(char)).casefold()


# Given names that are hardly ever anything else.
GIVEN = frozenset(
    """
    aaron abdul abdullah abigail adam adele adrian adriana agnes agnieszka ahmad ahmed aisha
    alan albert alberto alejandro alessandro alessia alex alexander alexandra alexandre alexandru
    alexis alfonso alfred ali alice alicia alina alison allison alzbeta amanda amelia amir amit
    amy ana anastasia andras andre andrea andreas andrei andrew andrzej angela angelika anil anita
    anja anjali ann anna anne annette annika anthony antoine anton antonia antonio arjun arthur
    arturo ashley astrid attila aurelie balazs barbara barnabas bartosz beata beatrice beatriz
    benedikt bence benjamin bernadett bernard bernd bertrand bethany birgit bjorn bogdan boglarka
    borbala boris brandon brenda brian brigitte bruno camille carla carlos carmen carol carolina
    caroline catherine cecilia celine charlotte chiara chloe christian christina christine
    christoph christophe christopher claire clara claudia claudio clement colin connor constantin
    cristian cristina csaba csilla cynthia damian daniel daniela daniele danielle danuta darren
    david deborah denis denise deepak diana diane diego dieter dimitri dirk dmitri dominik
    dominique donald dora dorota dorottya douglas eduardo edward ekaterina eleanor elena eleonora
    elif elisa elisabeth eliza elizabeth ellen emanuel emil emilia emilie emily emma emmanuel
    enrique eric erica erik erika erzsebet estelle esther eszter etienne eva evelyn ewa fabian
    fabio fatima federico felicia felipe ferenc fernanda fernando filip florence florian francesca
    francesco francine francisco francois frank franz frederic frederick frederik friedrich
    gabor gabriel gabriela gabriele gareth gary gavin genevieve geoffrey georg george georgia
    gerald gerard gergely gergo gerhard gianluca giovanni giulia giuseppe gloria gonzalo gregor
    gregory greta guillaume gunter gustav gustavo guy gyorgy gyula hannah hans harald harold
    harry hassan heather heidi heike heinrich helen helena helene helga henrik henry herbert
    hiroshi holger hugo hussein ian ibrahim ida ignacio igor ilona ines ingrid irena irene irina
    isabel isabella isabelle istvan ivan jacek jacob jacqueline jakub james jan jana jane janet
    janice janine janos jason javier jeffrey jennifer jeremy jerome jessica jesus jill jiri
    joan joanna joao joaquin jochen joel johan johann johanna johannes john jonas jonathan jorge
    jose josef joseph josephine joshua jozef jozsef juan judit judith julia julian juliana julie
    julien juliette julius jurgen justin justyna karel karen karin karl karolina karoly katalin
    katarina katarzyna katharina katherine kathleen kathrin kathryn katja katrin kayla keith
    kelly kenneth kevin kimberly kinga klara klaus konrad kristian kristina kristof krisztian
    krisztina krzysztof kurt kyle lajos larissa lars laszlo laura lauren laurence laurent lea
    leila lena leon leonardo leonie lewis lidia lilla lillian linda lisa livia lorena lorenzo
    louis louise luca lucas lucia lucie lucy ludwig luigi luis luisa lukas lukasz lydia
    maciej madeleine magdalena magdolna mahmoud malgorzata manfred manuel manuela marcel marcin
    marco marcos marek margaret margit maria mariana marianne marie marina mario marion marius
    marketa markus marta martha martin martina mary mateo mateusz mathias mathieu mathilde
    matteo matthew matthias maureen maurice mauricio maximilian maya megan mehmet melanie
    melinda melissa mercedes michael michaela michal michel michele michelle miguel mihai mihaly
    mikael mike mikhail miklos milan milena mirela miriam miroslav mohamed mohammad mohammed
    monica monika monique muhammad mustafa nadia nadine nancy naomi natalia natalie nathalie
    nathan neil nicholas nicolas nicole nigel niklas nikola nikolai nikolett nina noah noemi
    nora norbert oksana olaf oleg oleksandr olena olga oliver olivia olivier omar orsolya oscar
    oskar otto pablo pamela paolo patricia patricio patrick patrik paul paula paulina pauline
    pavel pawel pedro peter petr petra philip philipp philippe pierre piotr priya rachel radek
    rafael rahul raj rajesh ralf ramon raphael raquel raul raymond rebecca reka renata renate
    rene ricardo richard rita robert roberta roberto robin rodrigo roger roland rolf roman
    ronald rosa rosemary roxana ruben rudolf ruth ryan sabine sabrina salma samantha samir
    samuel sandor sandra sandrine sanjay sara sarah sebastian sergei sergio severine shannon
    sharon sheila shirley silke silvia simon simone sofia sofie sonia sonja sophia sophie stacy
    stanislav stefan stefania stefanie steffen stephane stephanie stephen steven stuart sunita
    suresh susan susana susanne suzanne sven svetlana sylvia sylvie szabolcs szilvia tamara
    tamas tanja tatiana teresa thaddeus theodor theresa thierry thomas tibor tiffany tim timea
    timothy tobias tomas tomasz torsten tracy ulrich ulrike ursula uwe valentin valentina
    valerie vanessa vera verena veronica veronika victor victoria vijay viktor viktoria vince
    vincent virginie vladimir volker waldemar walter wanda wendy werner wiktor wilhelm william
    wojciech wolfgang xavier yan yasmin yolanda youssef yuki yusuf yves yvette yvonne zachary
    zbigniew zoe zoltan zofia zsofia zsolt zsuzsanna
    adebayo aditya akira amara amina anders anh arash ayesha ayse bao beatrix burak chidi chinedu
    chioma deepika dinesh ebru emeka emre farah farid fatma ganesh hana haruto hassan imran ingo
    jean jia jordi jorg juhani kavita kenji khalid khadija kofi kwame lakshmi layla leticia linh
    mads magnus maryam matti mehdi mei minh murat naoki neha nguyen noura nuno olumide omer ondrej
    pekka pooja prakash pradeep ravi reza rohan rohit ruslan rustam sakura sanjeev satoshi selin
    seung shreya sipho soren sota svend takashi thabo thandiwe thi thiago tiago tuan ville vikram
    wei xiao yasser yui yuko yuto zainab zeynep
    """.split()
)

# Given names that are also ordinary words or terms. They count only next to a surname.
AMBIGUOUS = frozenset(
    """
    angel april art basil bill bob brook carter chance chase chuck cliff crystal dale dawn dean don
    drew earl eve faith frank gene gil glen grace grant hope iris ivy jack jade jay joe joy
    june ken lane lance lee lily mark mason max may miles mira nick norm olive pat pearl penny
    piper ray reed rich rob rock rod rose ruby ruby sage sam scott sean skip sky stan sue ted
    tom tony trinity violet wade ward will
    """.split()
)

# Capitalized words that follow or precede a name without being part of it, and words that
# make an ambiguous name an ordinary word again.
ORDINARY = frozenset(
    """
    a an the and or but if when while where what who why how this that these those it its he she
    they we you i in on at by for from to of with without as is are was were be been has have had
    do does did not no yes ok please thanks thank hello hi hey dear regards sincerely cheers best
    asked reported created updated assigned approved requested called emailed contacted wrote said
    added removed changed fixed closed opened resolved merged reviewed released deployed cancelled
    user users customer customers client clients account accounts admin administrator support team
    manager engineer developer owner author reporter assignee contact person employee member guest
    order orders payment payments invoice invoices service services server database table queue
    event events message messages request requests response error errors warning exception failed
    failure build release deployment ticket issue bug story epic task project product api http
    https url json xml sql html csv pdf id ids name names date time status state type value values
    test tests case cases page pages file files code class method function field string number
    monday tuesday wednesday thursday friday saturday sunday january february march april may june
    july august september october november december today yesterday tomorrow utc gmt cet
    as paid done read unread complete completed all each every new old first last next previous
    period day days week month year hour minute second inc ltd gmbh corp llc kft zrt plc
    azure aws google github gitlab jira notion kubernetes docker postgres mongo redis kafka
    after again all although also any apparently because both can could did either even every
    here her his however if its later let maybe my neither now once only our per perhaps please
    see should since so sorry still tell than then their there though too until via very would
    your before during between within into onto over under about above below than both most more
    access active address alert analytics app application archive async attempt attempts audit
    average back backlog backup balance bank bar base batch block board body bucket bus cache
    call calls capacity cart catalog center central change changes channel charge check checkout
    cloud cluster code collection column command commerce commit component concurrent config
    configuration connection connections console container content context control core count
    country coverage credit currency current cycle dashboard data dead debug default delay
    delivery depth design desk detail details dev device direct directory discount disk dns
    document documentation domain download draft drive duration edge email end endpoint engine
    entity environment exchange export external factory feature feed fee finance flow flag folder
    form format forward framework front function functions gateway general global grid handler
    head health height helm high home hook host hub image import inbound index info input instance
    integration interface internal internet inventory item items job jobs key kind lake language
    latency launch layer legal length letter level library license limit line link list load local
    log login logs loop low machine mail main manual map market master memory menu merchant merge
    metric metrics middleware migration mobile mode model module monitor move network node nodes
    notification null object octopus office offer online open operation operations option origin
    outbound outbox output package packet parameter parent parser partner party path pattern
    pipeline pipelines plan platform player point policy pool port portal power price pricing
    priority private process processor producer production profile program prometheus property
    protocol provider proxy public publisher pull purchase push python query quota random range
    rate raw real record recovery reference refund refunds region registry relay remote replica
    report repository reset resource rest result retries retry return risk role root route router
    rule run runtime safe sales sandbox scale schedule schema scope script search secret section
    security select sender sent session set settings shared shipping shop signal site size slot
    smart socket software source space sql stack staging standard storage store stream studio
    subject subscription success summary supplier sync system tax template tenant terms text third
    threshold throughput timeout token tool topic total trace tracking traffic transaction
    transfer transport trigger unit update upload usage vault vendor version view virtual volume
    wallet warehouse watch web webhook wire work worker workflow workspace zone java rust swift go
    spring angular express flask django rails terraform ansible elastic grafana microsoft entra
    iam identity amazon oracle linux ubuntu debian apache nginx
    """.split()
)

# Values of a person field that name no person.
NOBODY = frozenset(
    """
    - . ? admin administrator anonymous any app api bot client customer daemon default false guest
    azureuser ec2-user nonroot runner shared ubuntu vagrant vsts www-data
    agent backoffice batch buyer cron developer editor employee employees engineer everybody
    everyone external internal manager member members merchant moderator owner partner scheduler
    staff support supplier team tenant tester viewer visitor
    host localhost me mongo mongodb mysql n/a na nil no nobody none null operator postgres public
    root self service server string system test true undefined unknown user username worker yes
    """.split()
)
