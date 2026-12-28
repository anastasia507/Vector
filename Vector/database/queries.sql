
SELECT id,name,city,has_dormitory,has_military_dept FROM universities ORDER BY name;


SELECT p.id,u.name AS university,p.code,p.name,p.program_name,p.form,p.price,p.budget_places,p.passing_score,p.url
FROM programs p JOIN universities u ON u.id=p.university_id
WHERE (p.name ILIKE '%информат%' OR p.program_name ILIKE '%информат%') AND p.price <= 400000
ORDER BY p.price,p.id;


SELECT g.group_number,g.required_count,s.name,s.exam_type,o.min_score,o.min_score_budget,o.min_score_paid
FROM exam_groups g JOIN exam_options o ON o.group_id=g.id JOIN subjects s ON s.id=o.subject_id
WHERE g.program_id=1 ORDER BY g.group_number,s.name;


SELECT year,passing_score,passing_score_paid,average_score FROM program_statistics WHERE program_id=1 ORDER BY year;


SELECT p.id,p.name,p.program_name,c.name AS category,pc.confidence
FROM program_categories pc JOIN categories c ON c.id=pc.category_id JOIN programs p ON p.id=pc.program_id
ORDER BY c.name,p.id;
